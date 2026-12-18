"""Pure ASGI middleware for request IDs, timing headers and access logs."""

from __future__ import annotations

import logging
import time
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("uvicorn.error")


class RequestContextMiddleware:
    """Attach a request id, timing headers and one access log line per HTTP request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        raw_headers = dict(scope.get("headers") or [])
        incoming_id = raw_headers.get(b"x-request-id", b"").decode("latin-1").strip()
        request_id = incoming_id[:128] if incoming_id else uuid.uuid4().hex
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        started = time.perf_counter()
        status_code = 500

        async def send_with_context(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                headers = list(message.get("headers") or [])
                headers.append((b"x-request-id", request_id.encode("latin-1")))
                headers.append((b"x-process-time-ms", f"{elapsed_ms:.2f}".encode("ascii")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_context)
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            client = scope.get("client")
            client_host = str(client[0]) if client else "-"
            logger.info(
                "%s %s -> %s (%.2fms) client=%s request_id=%s",
                scope.get("method", ""),
                scope.get("path", ""),
                status_code,
                elapsed_ms,
                client_host,
                request_id,
            )


__all__ = ["RequestContextMiddleware"]
