import asyncio
from typing import Literal

from fastapi import FastAPI
from fastapi.responses import JSONResponse

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

ServiceName = Literal["payment", "product"]
ResponseMode = Literal["normal", "slow", "error", "timeout"]

service_modes: dict[ServiceName, ResponseMode] = {
    "payment": "normal",
    "product": "normal",
}
response_delays = {"normal": 0.120, "slow": 2.5, "error": 0.350, "timeout": 7.0}


async def health_response(service: ServiceName) -> JSONResponse:
    mode = service_modes[service]
    await asyncio.sleep(response_delays[mode])
    if mode == "error":
        return JSONResponse({"status": "unavailable"}, status_code=500)
    return JSONResponse({"status": "healthy"})


@app.get("/payment/health")
async def payment_health() -> JSONResponse:
    return await health_response("payment")


@app.get("/product/health")
async def product_health() -> JSONResponse:
    return await health_response("product")


@app.post("/control/{service}/{mode}")
async def set_service_mode(service: ServiceName, mode: ResponseMode) -> dict[str, str]:
    service_modes[service] = mode
    return {"service": service, "mode": mode}
