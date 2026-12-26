import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal, Self

import httpx
from fastapi import FastAPI, HTTPException, Path as PathParameter, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .alerts import send_telegram
from .monitor import Monitor
from .storage import DuplicateServiceURL, Service, Storage

DATABASE_PATH = Path(__file__).resolve().parents[1] / "data" / "monitor.db"
STATIC_PATH = Path(__file__).parent / "static"
ServiceID = Annotated[int, PathParameter(ge=1, le=2**63 - 1)]


class ServiceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    url: Literal[
        "http://127.0.0.1:8001/payment/health",
        "http://127.0.0.1:8001/product/health",
    ]
    interval_seconds: float = Field(default=60, gt=0, allow_inf_nan=False, strict=True)
    timeout_seconds: float = Field(default=5, gt=0, allow_inf_nan=False, strict=True)
    slow_threshold_ms: float = Field(default=1000, gt=0, allow_inf_nan=False, strict=True)

    @model_validator(mode="after")
    def validate_threshold(self) -> Self:
        if self.slow_threshold_ms >= self.timeout_seconds * 1000:
            raise ValueError("The slow threshold must be below the total timeout.")
        return self


def create_app(
    database_path: Path = DATABASE_PATH, transport: httpx.AsyncBaseTransport | None = None,
    *, sender=None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        storage = Storage(database_path)
        try:
            async with httpx.AsyncClient(
                timeout=None, follow_redirects=False, trust_env=False, transport=transport
            ) as client:
                monitor = Monitor(storage, client, sender)
                app.state.storage = storage
                app.state.monitor = monitor
                try:
                    monitor.start()
                    yield
                finally:
                    await monitor.close()
        finally:
            storage.close()

    app = FastAPI(title="REST API Monitor", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=STATIC_PATH), name="static")

    @app.get("/", include_in_schema=False)
    async def dashboard() -> FileResponse:
        return FileResponse(STATIC_PATH / "index.html")

    @app.get("/dashboard")
    async def overview(request: Request) -> dict:
        storage = request.app.state.storage
        now = datetime.now(UTC)
        services = [storage.dashboard_service(service, now) for service in storage.active_services()]
        counts = {state: sum(s["status"] == state for s in services)
                  for state in ("Normal", "Slow", "Unavailable")}
        return {"as_of": now, "counts": {"Total Services": len(services), **counts}, "services": services}

    @app.get("/dashboard/{service_id}")
    async def service_dashboard(service_id: ServiceID, request: Request) -> dict:
        storage = request.app.state.storage
        service = await get_service(service_id, request)
        now = datetime.now(UTC)
        return {"as_of": now, "service": storage.dashboard_service(service, now, detail=True)}

    @app.exception_handler(DuplicateServiceURL)
    async def duplicate_url(_request: Request, _error: DuplicateServiceURL) -> JSONResponse:
        return JSONResponse({"detail": "An active service already uses this URL."}, status_code=409)

    def find_service(storage: Storage, service_id: int) -> Service:
        service = storage.get_service(service_id)
        if service is None:
            raise HTTPException(status_code=404, detail="Service not found.")
        return service

    @app.post("/services", status_code=201)
    async def create_service(settings: ServiceInput, request: Request) -> Service:
        service = request.app.state.storage.create_service(settings.model_dump())
        request.app.state.monitor.set_service(service)
        return service

    @app.get("/services")
    async def list_services(request: Request) -> list[Service]:
        return request.app.state.storage.active_services()

    @app.get("/services/{service_id}")
    async def get_service(service_id: ServiceID, request: Request) -> Service:
        service = find_service(request.app.state.storage, service_id)
        if not service.active:
            raise HTTPException(status_code=404, detail="Service not found.")
        return service

    @app.put("/services/{service_id}")
    async def update_service(service_id: ServiceID, settings: ServiceInput, request: Request) -> Service:
        service = request.app.state.storage.update_service(service_id, settings.model_dump())
        if service is None:
            raise HTTPException(status_code=404, detail="Service not found.")
        request.app.state.monitor.set_service(service)
        return service

    @app.delete("/services/{service_id}", status_code=204)
    async def delete_service(service_id: ServiceID, request: Request) -> Response:
        if not request.app.state.storage.deactivate_service(service_id):
            raise HTTPException(status_code=404, detail="Service not found.")
        await request.app.state.monitor.remove_service(service_id)
        return Response(status_code=204)

    @app.get("/services/{service_id}/checks")
    async def get_checks(service_id: ServiceID, request: Request) -> list[dict]:
        storage = request.app.state.storage
        find_service(storage, service_id)
        return storage.checks(service_id)

    @app.get("/services/{service_id}/incidents")
    async def get_incidents(service_id: ServiceID, request: Request) -> list[dict]:
        storage = request.app.state.storage
        find_service(storage, service_id)
        return storage.incidents(service_id)

    @app.get("/services/{service_id}/metrics")
    async def get_metrics(service_id: ServiceID, request: Request) -> dict:
        storage = request.app.state.storage
        return storage.metrics(find_service(storage, service_id))

    return app


def configured_sender():
    if os.getenv("TELEGRAM_BOT_TOKEN", "").strip() and os.getenv("TELEGRAM_CHAT_ID", "").strip():
        return send_telegram
    return None


app = create_app(sender=configured_sender())
