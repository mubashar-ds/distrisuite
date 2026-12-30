"""DistriSuite FastAPI application."""

import asyncio
import tomllib
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Response
from psycopg import Error as PsycopgError
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from distri.api.errors import install_errors
from distri.api.receiving import router as receiving_router
from distri.api.routes import router
from distri.api.runtime import Database, lifespan
from distri.api.sales import router as sales_router
from distri.db.readiness import database_ready

READINESS_TIMEOUT = 4.0
# uv runs this project directly from source (package = false).
with (Path(__file__).resolve().parents[1] / "pyproject.toml").open("rb") as project:
    VERSION = tomllib.load(project)["project"]["version"]


class LivenessResponse(BaseModel):
    status: Literal["ok"]


class ReadyResponse(BaseModel):
    status: Literal["ready"] = "ready"


class UnavailableResponse(BaseModel):
    status: Literal["unavailable"] = "unavailable"


app = FastAPI(title="DistriSuite API", version=VERSION, debug=False, lifespan=lifespan)
app.state.database = Database()
install_errors(app)
app.include_router(router)
app.include_router(receiving_router)
app.include_router(sales_router)


@app.get(
    "/health/live",
    response_model=LivenessResponse,
    tags=["Health"],
    summary="Check API liveness",
    description="Confirm that the API can respond without checking external services.",
)
async def liveness() -> LivenessResponse:
    return LivenessResponse(status="ok")


@app.get(
    "/health/ready",
    response_model=ReadyResponse,
    responses={503: {"model": UnavailableResponse}},
    tags=["Health"],
    summary="Check application access to PostgreSQL",
)
async def readiness(response: Response) -> ReadyResponse | Response:
    response.headers["Cache-Control"] = "no-store"
    try:
        async with asyncio.timeout(READINESS_TIMEOUT):
            ready = await asyncio.to_thread(database_ready)
    except (OSError, ValueError, RuntimeError, SQLAlchemyError, PsycopgError):
        # Driver and settings diagnostics can contain private connection details.
        ready = False
    if ready:
        return ReadyResponse()
    return Response(
        UnavailableResponse().model_dump_json(),
        status_code=503,
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )
