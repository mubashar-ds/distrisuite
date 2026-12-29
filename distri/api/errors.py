"""Keep validation input, token and driver diagnostics outside the HTTP boundary."""

import logging
from time import monotonic
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

log = logging.getLogger("distri.operations")


class Problem(Exception):
    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code


class Detail(BaseModel):
    code: str
    request_id: str


class ErrorResponse(BaseModel):
    error: Detail


def failure(request: Request, status: int, code: str) -> JSONResponse:
    request.state.outcome = code
    return JSONResponse(
        {"error": {"code": code, "request_id": request.state.request_id}},
        status_code=status,
        headers={"WWW-Authenticate": "Bearer"} if status == 401 else None,
    )


class OperationBoundary:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        state = request.state
        state.request_id = uuid4().hex
        started = monotonic()
        status = None
        bytes_read = 0

        async def bounded_receive():
            nonlocal bytes_read
            message = await receive()
            bytes_read += len(message.get("body", b""))
            if bytes_read > 128 * 1024:
                raise HTTPException(413)
            return message

        async def respond(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message["headers"].extend(
                    [
                        (b"x-request-id", state.request_id.encode()),
                        (b"cache-control", b"no-store"),
                    ]
                )
            await send(message)

        try:
            await self.app(scope, bounded_receive, respond)
        except Exception:
            if status is not None:
                raise
            await failure(request, 500, "INTERNAL_ERROR")(scope, receive, respond)
        finally:
            log.info(
                "business_request",
                extra={
                    "request_id": state.request_id,
                    "actor": getattr(state, "actor", None),
                    "business": getattr(state, "business", None),
                    "operation": getattr(scope.get("route"), "name", None),
                    "http_status": status,
                    "outcome": getattr(state, "outcome", "success"),
                    "elapsed_ms": int((monotonic() - started) * 1000),
                },
            )


def install_errors(app: FastAPI):
    app.add_middleware(OperationBoundary)

    @app.exception_handler(Problem)
    async def problem(request: Request, exc: Problem):
        return failure(request, exc.status, exc.code)

    @app.exception_handler(RequestValidationError)
    async def validation(request: Request, exc: RequestValidationError):
        if any(e["type"] == "json_invalid" for e in exc.errors()):
            return failure(request, 400, "MALFORMED_JSON")
        return failure(request, 422, "INVALID_INPUT")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        from fastapi.exception_handlers import http_exception_handler

        if request.url.path.startswith("/api/"):
            return failure(
                request,
                exc.status_code,
                {404: "NOT_FOUND", 413: "BODY_TOO_LARGE"}.get(
                    exc.status_code, "HTTP_ERROR"
                ),
            )
        return await http_exception_handler(request, exc)
