"""Persistent MCP session manager owned by a dedicated event-loop thread.

Keeps one long-lived session context per server on a daemon asyncio loop and
dispatches loop-agnostic calls from any thread/event loop to that loop.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Coroutine, Iterable, Mapping
from typing import Any, TypeVar

from travel_agent.tools.mcp.session_models import (
    MCPSessionClientProtocol,
    MCPSessionProtocol,
    MCPSessionUnavailableError,
    PersistentMCPTool,
    _ServerState,
    _tool_field,
    _tool_schema,
)

T = TypeVar("T")

_DEFAULT_CONNECT_TIMEOUT_SECONDS = 15.0
_DEFAULT_MAX_CONCURRENT_CALLS = 4
_DEFAULT_RECONNECT_COOLDOWN_SECONDS = 5.0
_DEFAULT_SHUTDOWN_TIMEOUT_SECONDS = 10.0


class MCPSessionManager:
    """Own persistent MCP sessions on one dedicated background asyncio loop."""

    def __init__(
        self,
        client: MCPSessionClientProtocol | Any,
        *,
        connect_timeout_seconds: float = _DEFAULT_CONNECT_TIMEOUT_SECONDS,
        max_concurrent_calls_per_server: int = _DEFAULT_MAX_CONCURRENT_CALLS,
        reconnect_cooldown_seconds: float = _DEFAULT_RECONNECT_COOLDOWN_SECONDS,
        shutdown_timeout_seconds: float = _DEFAULT_SHUTDOWN_TIMEOUT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        thread_name: str = "mcp-session-loop",
    ) -> None:
        if connect_timeout_seconds <= 0:
            raise ValueError("connect_timeout_seconds must be positive")
        if max_concurrent_calls_per_server < 1:
            raise ValueError("max_concurrent_calls_per_server must be at least 1")
        if reconnect_cooldown_seconds < 0:
            raise ValueError("reconnect_cooldown_seconds must not be negative")
        if shutdown_timeout_seconds <= 0:
            raise ValueError("shutdown_timeout_seconds must be positive")
        self.client = client
        self.connect_timeout_seconds = float(connect_timeout_seconds)
        self.max_concurrent_calls_per_server = int(max_concurrent_calls_per_server)
        self.reconnect_cooldown_seconds = float(reconnect_cooldown_seconds)
        self.shutdown_timeout_seconds = float(shutdown_timeout_seconds)
        self._clock = clock
        self._thread_name = thread_name
        self._state_lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._closed = False
        self._shutdown_complete_on_loop = False
        self._servers: dict[str, _ServerState] = {}
        self._active_tasks: set[asyncio.Task[Any]] = set()

    @property
    def is_closed(self) -> bool:
        """Return whether ``close`` or ``shutdown`` has been requested."""
        with self._state_lock:
            return self._closed

    @property
    def is_running(self) -> bool:
        """Return whether the dedicated event-loop thread is alive."""
        with self._state_lock:
            thread = self._thread
        return thread is not None and thread.is_alive()

    def _ensure_thread_locked(self) -> asyncio.AbstractEventLoop:
        """Start the manager thread if needed; caller must hold the state lock."""
        if self._closed:
            raise RuntimeError("MCPSessionManager is closed")
        if self._thread is not None and self._thread.is_alive() and self._loop is not None:
            return self._loop
        ready = threading.Event()
        self._loop = None
        thread = threading.Thread(
            target=self._thread_main,
            args=(ready,),
            name=self._thread_name,
            daemon=True,
        )
        self._thread = thread
        thread.start()
        if not ready.wait(timeout=5.0):
            raise RuntimeError("MCP session manager thread failed to start")
        loop = self._loop
        if loop is None:
            raise RuntimeError("MCP session manager loop is unavailable")
        return loop

    def _thread_main(self, ready: threading.Event) -> None:
        """Run the dedicated manager event loop until ``loop.stop`` is called."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        ready.set()
        try:
            loop.run_forever()
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.run_until_complete(loop.shutdown_asyncgens())
                loop.run_until_complete(loop.shutdown_default_executor())
            finally:
                loop.close()
                self._loop = None

    async def start(self) -> None:
        """Start the dedicated event-loop thread if it is not running."""
        with self._state_lock:
            self._ensure_thread_locked()

    async def _run_tracked(
        self,
        factory: Callable[[], Coroutine[Any, Any, T]],
    ) -> T:
        """Run one operation on the manager loop while tracking it for shutdown."""
        task = asyncio.current_task()
        if task is not None:
            self._active_tasks.add(task)
        try:
            return await factory()
        finally:
            if task is not None:
                self._active_tasks.discard(task)

    async def _dispatch(self, factory: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """Run an operation on the manager loop and await its result."""
        running = asyncio.get_running_loop()
        with self._state_lock:
            if self._closed:
                raise RuntimeError("MCPSessionManager is closed")
            if self._thread is not None and self._thread.is_alive() and self._loop is running:
                future = None
                coro = self._run_tracked(factory)
            else:
                loop = self._ensure_thread_locked()
                coro = self._run_tracked(factory)
                try:
                    future = asyncio.run_coroutine_threadsafe(coro, loop)
                except RuntimeError:
                    coro.close()
                    raise
        if future is None:
            return await coro
        try:
            return await asyncio.wrap_future(future)
        except asyncio.CancelledError:
            future.cancel()
            raise

    def _server_state(self, server_name: str) -> _ServerState:
        """Return loop-local server state, creating it on first use."""
        state = self._servers.get(server_name)
        if state is None:
            state = _ServerState(
                server_name=server_name,
                lock=asyncio.Lock(),
                semaphore=asyncio.Semaphore(self.max_concurrent_calls_per_server),
            )
            self._servers[server_name] = state
        return state

    async def _session_owner(self, state: _ServerState) -> None:
        """Enter and hold one server session context inside a single owner task."""
        context_manager: Any = None
        entered = False
        assert state.stop_event is not None
        assert state.ready is not None
        try:
            try:
                context_manager = self.client.session(state.server_name)
                async with asyncio.timeout(self.connect_timeout_seconds):
                    session = await context_manager.__aenter__()
            except TimeoutError as exc:
                raise TimeoutError(
                    f"MCP server {state.server_name!r} connect timed out after "
                    f"{self.connect_timeout_seconds:.3f}s"
                ) from exc
            entered = True
            state.session = session
            state.ready.set()
            await state.stop_event.wait()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state.error = exc
        finally:
            if entered and context_manager is not None:
                try:
                    await context_manager.__aexit__(None, None, None)
                except Exception as exc:
                    if state.error is None:
                        state.error = exc
            state.session = None
            state.ready.set()

    async def _drop_owner(self, state: _ServerState) -> None:
        """Stop and await the owner task, exiting its session context cleanly."""
        task = state.owner_task
        if state.stop_event is not None:
            state.stop_event.set()
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                if state.error is None:
                    state.error = exc
        state.owner_task = None
        state.ready = None
        state.stop_event = None
        state.session = None

    async def _ensure_session(self, state: _ServerState) -> Any:
        """Return the active session or lazily connect under the server lock."""
        async with state.lock:
            if (
                state.owner_task is not None
                and not state.owner_task.done()
                and state.session is not None
            ):
                state.last_error = None
                return state.session

            if state.owner_task is None or state.owner_task.done():
                if state.owner_task is not None:
                    await self._drop_owner(state)
                now = self._clock()
                if state.cooldown_until is not None and now < state.cooldown_until:
                    raise MCPSessionUnavailableError(
                        state.server_name,
                        retry_after_seconds=state.cooldown_until - now,
                        last_error=state.last_error,
                    )
                state.cooldown_until = None
                state.error = None
                state.ready = asyncio.Event()
                state.stop_event = asyncio.Event()
                state.owner_task = asyncio.create_task(
                    self._session_owner(state),
                    name=f"mcp-session-{state.server_name}",
                )
            # Otherwise a previous waiter was cancelled while the connect
            # attempt is still in flight; share that connect.

            assert state.ready is not None
            await state.ready.wait()
            if (
                state.session is not None
                and state.owner_task is not None
                and not state.owner_task.done()
            ):
                state.last_error = None
                return state.session

            error: BaseException = state.error or ConnectionError(
                f"MCP server {state.server_name!r} session ended before it was ready"
            )
            await self._drop_owner(state)
            state.cooldown_until = self._clock() + self.reconnect_cooldown_seconds
            state.last_error = error
            raise error

    async def _invalidate_session(
        self,
        state: _ServerState,
        failed_session: Any,
        error: Exception,
    ) -> None:
        """Close a failed session, enter cooldown and allow a later reconnect."""
        async with state.lock:
            if state.session is not failed_session:
                return
            state.last_error = error
            await self._drop_owner(state)
            state.cooldown_until = self._clock() + self.reconnect_cooldown_seconds

    async def _list_tools_on_loop(self, server_name: str) -> list[PersistentMCPTool]:
        """List tools on a persistent session and wrap each tool descriptor."""
        if not server_name.strip():
            raise ValueError("server_name must not be empty")
        state = self._server_state(server_name)
        async with state.semaphore:
            session = await self._ensure_session(state)
            try:
                result = await session.list_tools()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self._invalidate_session(state, session, exc)
                raise
        if isinstance(result, Mapping) and "tools" in result:
            raw_tools: Any = result["tools"]
        else:
            raw_tools = getattr(result, "tools", result)
        if raw_tools is None:
            raw_tools = ()
        if not isinstance(raw_tools, Iterable):
            raise TypeError("MCP list_tools result does not contain an iterable of tools")
        wrappers: list[PersistentMCPTool] = []
        for raw in raw_tools:
            name = str(_tool_field(raw, "name", "") or "").strip()
            if not name:
                continue
            wrappers.append(
                PersistentMCPTool(
                    manager=self,
                    server_name=server_name,
                    name=name,
                    description=str(_tool_field(raw, "description", "") or ""),
                    input_schema=_tool_schema(raw),
                )
            )
        return wrappers

    async def _call_tool_on_loop(
        self,
        server_name: str,
        tool_name: str,
        arguments: Mapping[str, Any],
    ) -> Any:
        """Invoke one tool on the persistent session for ``server_name``."""
        if not server_name.strip():
            raise ValueError("server_name must not be empty")
        if not tool_name.strip():
            raise ValueError("tool_name must not be empty")
        state = self._server_state(server_name)
        async with state.semaphore:
            session = await self._ensure_session(state)
            try:
                return await session.call_tool(tool_name, dict(arguments))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self._invalidate_session(state, session, exc)
                raise

    async def list_tools(self, server_name: str) -> list[PersistentMCPTool]:
        """Return persistent tool wrappers discovered on ``server_name``."""
        return await self._dispatch(lambda: self._list_tools_on_loop(server_name))

    async def call_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: Mapping[str, Any],
    ) -> Any:
        """Invoke an MCP tool on the persistent session and return its raw result.

        Session/call exceptions propagate unchanged for ``classify_mcp_error``;
        connect timeouts raise ``TimeoutError`` and cooldown rejections raise
        ``MCPSessionUnavailableError``.
        """
        return await self._dispatch(
            lambda: self._call_tool_on_loop(server_name, tool_name, arguments)
        )

    async def _shutdown_on_loop(self) -> None:
        """Cancel active operations and close every session context on the loop."""
        if self._shutdown_complete_on_loop:
            return
        self._shutdown_complete_on_loop = True
        active = [task for task in self._active_tasks if not task.done()]
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        owners: list[asyncio.Task[None]] = []
        for state in self._servers.values():
            if state.stop_event is not None:
                state.stop_event.set()
            if state.owner_task is not None and not state.owner_task.done():
                if state.session is None:
                    state.owner_task.cancel()
                owners.append(state.owner_task)
        if owners:
            done, pending = await asyncio.wait(
                owners,
                timeout=self.shutdown_timeout_seconds,
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                if not task.cancelled():
                    task.exception()
        self._servers.clear()

    def _schedule_shutdown(
        self,
        loop: asyncio.AbstractEventLoop,
    ) -> Any:
        """Schedule manager-loop shutdown, returning None if the loop is stopping."""
        if not loop.is_running():
            return None
        coro = self._shutdown_on_loop()
        try:
            return asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            coro.close()
            return None

    @staticmethod
    def _stop_loop(loop: asyncio.AbstractEventLoop) -> None:
        """Request the dedicated loop to stop, ignoring an already closed loop."""
        try:
            loop.call_soon_threadsafe(loop.stop)
        except RuntimeError:
            pass

    def _finalize_thread(self, thread: threading.Thread) -> None:
        """Clear thread references after the loop thread has terminated."""
        if thread.is_alive():
            return
        with self._state_lock:
            if self._thread is thread:
                self._thread = None
                self._loop = None

    def shutdown(self, timeout: float | None = None) -> None:
        """Synchronously close sessions and stop the loop thread (idempotent)."""
        wait_seconds = self.shutdown_timeout_seconds if timeout is None else max(0.0, timeout)
        with self._state_lock:
            self._closed = True
            loop = self._loop
            thread = self._thread
        if thread is None:
            return
        if thread is threading.current_thread():
            if loop is not None:
                self._stop_loop(loop)
            return
        if loop is not None and loop.is_running():
            future = self._schedule_shutdown(loop)
            if future is not None:
                try:
                    future.result(timeout=wait_seconds)
                except Exception:  # noqa: BLE001 - shutdown must stay best-effort
                    future.cancel()
            self._stop_loop(loop)
        thread.join(timeout=wait_seconds)
        self._finalize_thread(thread)

    async def close(self) -> None:
        """Asynchronously close sessions and join the manager thread."""
        with self._state_lock:
            self._closed = True
            loop = self._loop
            thread = self._thread
        if thread is None:
            return
        if loop is not None and loop.is_running():
            running = asyncio.get_running_loop()
            if running is loop:
                await self._shutdown_on_loop()
            else:
                future = self._schedule_shutdown(loop)
                if future is not None:
                    try:
                        await asyncio.wrap_future(future)
                    except asyncio.CancelledError:
                        future.cancel()
                        raise
                    except RuntimeError:
                        future.cancel()
            self._stop_loop(loop)
        if thread is not threading.current_thread():
            await asyncio.to_thread(thread.join, self.shutdown_timeout_seconds)
        self._finalize_thread(thread)


__all__ = [
    "MCPSessionClientProtocol",
    "MCPSessionManager",
    "MCPSessionProtocol",
    "MCPSessionUnavailableError",
    "PersistentMCPTool",
]
