"""DistriSuite FastAPI application."""

from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel


class LivenessResponse(BaseModel):
    status: Literal["ok"]


app = FastAPI(title="DistriSuite API", debug=False)


@app.get(
    "/health/live",
    response_model=LivenessResponse,
    tags=["Health"],
    summary="Check API liveness",
    description="Confirm that the API can respond without checking external services.",
)
async def liveness() -> LivenessResponse:
    return LivenessResponse(status="ok")
