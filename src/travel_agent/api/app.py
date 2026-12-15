"""FastAPI application exposing trip planning, approval and delivery endpoints."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from travel_agent.api.schemas import (
    CreateTripRequest,
    PackageView,
    ReplanRequest,
    ResumeRequest,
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
from travel_agent.config import Settings
from travel_agent.config import settings as default_settings
from travel_agent.services.approval_store import ApprovalStore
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

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        del application
        try:
            yield
        finally:
            service.close()

    app = FastAPI(
        title=resolved_settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.service = service
    app.state.settings = resolved_settings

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
    def tools_status() -> dict[str, object]:
        return {
            "registered": service.registry.names(),
            "availability": service.tool_availability,
        }

    @app.post("/trips", response_model=TripView)
    def create_trip(payload: CreateTripRequest) -> TripView:
        return service.create_trip(payload)

    @app.get("/trips/{trip_id}", response_model=TripView)
    def get_trip(trip_id: str) -> TripView:
        return service.get_trip(trip_id)

    @app.post("/trips/{trip_id}/resume", response_model=TripView)
    def resume_trip(trip_id: str, payload: ResumeRequest) -> TripView:
        return service.resume_trip(trip_id, payload)

    @app.post("/trips/{trip_id}/replan", response_model=TripView)
    def replan_trip(trip_id: str, payload: ReplanRequest | None = None) -> TripView:
        return service.replan_trip(trip_id, payload if payload is not None else ReplanRequest())

    @app.get("/trips/{trip_id}/package", response_model=PackageView)
    def get_package(trip_id: str) -> PackageView:
        return service.get_package(trip_id)

    return app


app = create_app()


__all__ = ["app", "create_app"]
