"""FastAPI application exposing trip planning, approval and delivery endpoints."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from travel_agent.api.middleware import RequestContextMiddleware
from travel_agent.api.schemas import (
    CreateTripRequest,
    PackageView,
    ReplanRequest,
    ResumeRequest,
    TripSummary,
    TripView,
)
from travel_agent.api.service import (
    InvalidResumeError,
    PackageNotFoundError,
    ReplanNotAllowedError,
    TravelService,
    TravelServiceError,
    TripNotFoundError,
)
from travel_agent.api.trips import _request_id_for_trip
from travel_agent.config import Settings
from travel_agent.config import settings as default_settings
from travel_agent.domain.enums import RunStatus, WorkflowStatus
from travel_agent.services.approval_store import ApprovalStore
from travel_agent.services.run_coordinator import RunCoordinator
from travel_agent.services.run_store import TripRun, TripRunStore
from travel_agent.tools.gateway import ToolGateway
from travel_agent.tools.registry import ToolRegistry


def create_app(
    service: TravelService | None = None,
    *,
    settings: Settings | None = None,
    approval_store: ApprovalStore | None = None,
    gateway: ToolGateway | None = None,
    registry: ToolRegistry | None = None,
    graph: Any | None = None,
    graph_builder: Any | None = None,
    coordinator: RunCoordinator | None = None,
) -> FastAPI:
    """Create the FastAPI app, optionally with an injected fake service/graph."""

    resolved_settings = settings if settings is not None else default_settings
    if service is None:
        service = TravelService(
            settings=resolved_settings,
            approval_store=approval_store,
            gateway=gateway,
            registry=registry,
            graph=graph,
            graph_builder=graph_builder,
        )
    elif settings is None:
        resolved_settings = service.settings

    run_db_path = resolved_settings.run_db_path or str(
        Path(resolved_settings.data_dir) / "runs.sqlite"
    )
    coordinators: list[RunCoordinator] = [coordinator] if coordinator is not None else []

    def _get_coordinator() -> RunCoordinator:
        if not coordinators:
            coordinators.append(
                RunCoordinator(
                    service,
                    TripRunStore(run_db_path),
                )
            )
        app.state.coordinator = coordinators[0]
        return coordinators[0]

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        del application
        active = _get_coordinator()
        active.ensure_started()
        if hasattr(service, "start_mcp_warmup"):
            service.start_mcp_warmup()
        try:
            yield
        finally:
            if hasattr(service, "stop_mcp_warmup"):
                await service.stop_mcp_warmup()
            active.shutdown()
            service.close()

    app = FastAPI(
        title=resolved_settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.service = service
    app.state.settings = resolved_settings
    app.state.coordinator = coordinator

    frontend_dist = Path(__file__).resolve().parents[3] / "frontend" / "dist"
    frontend_index = frontend_dist / "index.html"

    def _spa_for_navigation(request: Request) -> FileResponse | None:
        """Serve the built SPA for browser navigations colliding with API paths."""

        if not frontend_index.is_file():
            return None
        accept = request.headers.get("accept", "")
        if "text/html" not in accept:
            return None
        return FileResponse(
            frontend_index,
            headers={"Cache-Control": "no-cache", "Vary": "Accept"},
        )

    allowed_origins = [
        origin.strip() for origin in resolved_settings.cors_origins.split(",") if origin.strip()
    ]
    if allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=allowed_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    app.add_middleware(RequestContextMiddleware)

    @app.exception_handler(TravelServiceError)
    async def _handle_service_error(
        request: Request,
        exc: TravelServiceError,
    ) -> JSONResponse:
        del request
        if isinstance(exc, (TripNotFoundError, PackageNotFoundError)):
            status_code = 404
        elif isinstance(exc, ReplanNotAllowedError):
            status_code = 409
        elif isinstance(exc, InvalidResumeError):
            status_code = 400
        else:
            status_code = 400
        detail = str(exc) or type(exc).__name__
        return JSONResponse(
            status_code=status_code,
            content={"detail": detail, "error": type(exc).__name__},
        )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/tools/status")
    async def tools_status(refresh: bool = False) -> dict[str, object]:
        await service.discover_mcp_tools(force=refresh)
        return {
            "registered": service.registry.names(),
            "availability": service.tool_availability,
            "servers": service.mcp_server_diagnostics(),
        }

    @app.get("/trips", response_model=list[TripSummary])
    def list_trips(request: Request) -> list[TripSummary] | FileResponse:
        spa = _spa_for_navigation(request)
        if spa is not None:
            return spa
        return service.list_trips()

    @app.post("/trips", response_model=TripView)
    def create_trip(
        payload: CreateTripRequest,
        background: bool = False,
    ) -> TripView:
        if background:
            run = _get_coordinator().submit_create(payload)
            return TripView(
                trip_id=run.trip_id,
                thread_id=run.thread_id,
                request_id=_request_id_for_trip(run.trip_id),
                status=WorkflowStatus.PLANNING,
                progress=0.0,
                revision=1,
                interrupts=[],
            )
        return service.create_trip(payload)

    @app.get("/trips/{trip_id}", response_model=TripView)
    def get_trip(trip_id: str, request: Request) -> TripView | FileResponse:
        spa = _spa_for_navigation(request)
        if spa is not None:
            return spa
        return service.get_trip(trip_id)

    @app.delete("/trips/{trip_id}", status_code=204)
    def delete_trip(trip_id: str) -> Response:
        coordinator = _get_coordinator()
        latest = coordinator.latest_run(trip_id)
        if latest is not None and latest.status in {RunStatus.QUEUED, RunStatus.RUNNING}:
            raise HTTPException(
                status_code=409,
                detail="行程正在执行，请等待完成后再删除",
            )
        service.delete_trip(trip_id)
        coordinator.store.delete_trip(trip_id)
        return Response(status_code=204)

    @app.post("/trips/{trip_id}/resume", response_model=TripView)
    def resume_trip(
        trip_id: str,
        payload: ResumeRequest,
        background: bool = False,
    ) -> TripView:
        if background:
            _get_coordinator().submit_resume(trip_id, payload)
            return service.get_trip(trip_id)
        return service.resume_trip(trip_id, payload)

    @app.post("/trips/{trip_id}/replan", response_model=TripView)
    def replan_trip(
        trip_id: str,
        payload: ReplanRequest | None = None,
        background: bool = False,
    ) -> TripView:
        request_payload = payload if payload is not None else ReplanRequest()
        if background:
            _get_coordinator().submit_replan(trip_id, request_payload)
            return service.get_trip(trip_id)
        return service.replan_trip(trip_id, request_payload)

    @app.get("/trips/{trip_id}/runs/latest", response_model=TripRun)
    def latest_trip_run(trip_id: str) -> TripRun:
        run = _get_coordinator().latest_run(trip_id)
        if run is None:
            raise TripNotFoundError(f"暂无执行任务: {trip_id}")
        return run

    @app.get("/trips/{trip_id}/runs", response_model=list[TripRun])
    def list_trip_runs(trip_id: str) -> list[TripRun]:
        return _get_coordinator().list_runs(trip_id)

    @app.get("/trips/{trip_id}/events")
    async def trip_events(
        trip_id: str,
        request: Request,
        follow: bool = True,
        after_seq: int = 0,
    ) -> StreamingResponse:
        start_seq = max(0, after_seq)
        header_value = request.headers.get("last-event-id", "").strip()
        if header_value.isdigit():
            start_seq = max(start_seq, int(header_value))
        coordinator = _get_coordinator()
        stream = coordinator.stream_events(
            trip_id,
            after_seq=start_seq,
            follow=follow,
        )
        return StreamingResponse(
            stream,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/trips/{trip_id}/package", response_model=PackageView)
    def get_package(trip_id: str, request: Request) -> PackageView | FileResponse:
        spa = _spa_for_navigation(request)
        if spa is not None:
            return spa
        return service.get_package(trip_id)

    @app.get("/trips/{trip_id}/package/files/{filename}", response_class=FileResponse)
    def get_package_file(
        trip_id: str,
        filename: str,
        download: bool = False,
    ) -> FileResponse:
        file_path = service.resolve_package_file(trip_id, filename)
        return FileResponse(
            file_path,
            media_type=_package_media_type(filename),
            filename=filename if download else None,
        )

    if frontend_index.is_file():
        assets_dir = frontend_dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="frontend-assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_frontend(full_path: str) -> FileResponse:
            if full_path:
                candidate = (frontend_dist / full_path).resolve()
                if frontend_dist.resolve() in candidate.parents and candidate.is_file():
                    return FileResponse(candidate)
            return FileResponse(
                frontend_index,
                headers={"Cache-Control": "no-cache", "Vary": "Accept"},
            )

    return app


def _package_media_type(filename: str) -> str:
    """Return a content type for one approved package file."""

    return {
        ".html": "text/html; charset=utf-8",
        ".md": "text/markdown; charset=utf-8",
        ".json": "application/json",
        ".ics": "text/calendar; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
    }.get(Path(filename).suffix.lower(), "application/octet-stream")


app = create_app()


__all__ = ["app", "create_app"]
