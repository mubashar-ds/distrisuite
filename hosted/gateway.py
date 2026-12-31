"""Public entry point. Serves pages, owns sessions and forwards business requests.

The browser holds one opaque, HTTP-only cookie. This process maps it to a workspace
and adds that workspace's short-lived business token on the server.
"""

import asyncio
import json
import logging
import mimetypes
import time
from contextlib import asynccontextmanager
from pathlib import Path
from secrets import compare_digest
from uuid import uuid4

import httpx
from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from build_demo import render
from demo.server import MANAGE
from hosted.identity import ACTOR, WAREHOUSES
from hosted.limits import client_key
from hosted.settings import Settings
from hosted.workspaces import MODES, Refused, Workspaces

log = logging.getLogger("distri.gateway")
ROOT = Path(__file__).resolve().parents[1]
BODY_LIMIT = 128 * 1024
BODY_SECONDS = 15
WAITING_LIMIT = 40
FORWARDED = (b"content-type", b"idempotency-key", b"accept")

PAGE_POLICY = (
    "default-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)
# The static example has inline styles, no scripts and no network access.
EXAMPLE_POLICY = (
    "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)


def load_files() -> dict[str, tuple[bytes, str]]:
    """Read an explicit list. Nothing else on disk can be requested."""
    files = {}
    web = ROOT / "web"
    named = {
        "/": web / "hosted/index.html",
        "/demo": web / "hosted/demo.html",
    }
    for folder in (web / "operations", web / "hosted"):
        for path in folder.iterdir():
            if path.suffix in (".mjs", ".css", ".svg"):
                if "/" + path.name in named:
                    raise RuntimeError("Duplicate public file name")
                named["/" + path.name] = path
    named["/images/hosted-supplier.png"] = ROOT / "docs/images/hosted-supplier.png"
    for url, path in named.items():
        kind = (
            "text/javascript"
            if path.suffix == ".mjs"
            else mimetypes.types_map[path.suffix]
        )
        if kind.startswith("text/"):
            kind += "; charset=utf-8"
        files[url] = (path.read_bytes(), kind)
    files["/example"] = (render().encode(), "text/html; charset=utf-8")
    return files


def problem(status: int, code: str, retry_after: int = 0) -> JSONResponse:
    response = JSONResponse(
        {"error": {"code": code, "request_id": uuid4().hex}}, status_code=status
    )
    if retry_after:
        response.headers["Retry-After"] = str(retry_after)
    return response


async def read_body(request: Request, limit: int) -> bytes | None:
    body = bytearray()
    async with asyncio.timeout(BODY_SECONDS):
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > limit:
                return None
    return bytes(body)


async def read_command(request: Request) -> dict | JSONResponse:
    """Return a small JSON object, or the response that explains why there is none."""
    try:
        data = json.loads(await read_body(request, 1024) or b"")
    except (TimeoutError, ClientDisconnect):
        return problem(408, "REQUEST_TIMEOUT")
    except (ValueError, RecursionError):
        return problem(400, "MALFORMED_JSON")
    return data if isinstance(data, dict) else problem(422, "INVALID_INPUT")


class Boundary:
    """Apply host, origin and response policy to everything except health probes."""

    def __init__(self, app, settings: Settings):
        self.app, self.settings = app, settings

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith("/health/"):
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        host = request.headers.getlist("host")
        origin = self.settings.hosts.get(host[0]) if len(host) == 1 else None
        sent = request.headers.getlist("origin")
        trusted = origin and (
            sent == [origin] or (not sent and request.method in ("GET", "HEAD"))
        )

        async def respond(message):
            if message["type"] == "http.response.start":
                names = {name.lower() for name, _ in message["headers"]}
                policy = EXAMPLE_POLICY if scope["path"] == "/example" else PAGE_POLICY
                extra = {
                    "content-security-policy": policy,
                    "x-content-type-options": "nosniff",
                    "x-frame-options": "DENY",
                    "referrer-policy": "no-referrer",
                    "cross-origin-resource-policy": "same-origin",
                    "permissions-policy": "camera=(), microphone=(), geolocation=()",
                    "cache-control": "no-store",
                }
                if self.settings.secure:
                    extra["strict-transport-security"] = "max-age=31536000"
                message["headers"] = [
                    *message["headers"],
                    *(
                        (name.encode(), value.encode())
                        for name, value in extra.items()
                        if name.encode() not in names
                    ),
                ]
            await send(message)

        app = self.app if trusted else Response("Forbidden", status_code=403)
        await app(scope, receive, respond)


def create_gateway(settings: Settings, workspaces: Workspaces | None = None):
    files = load_files()
    spaces = workspaces or Workspaces(settings)
    cookie = "__Host-distri" if settings.secure else "distri"

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(
            trust_env=False,
            timeout=httpx.Timeout(25, connect=3),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
        ) as client:
            app.state.client = client
            await spaces.open()
            app.state.ready = True
            try:
                yield
            finally:
                app.state.ready = False
                await spaces.close()

    async def live(request):
        # Restart only when every slot is stuck, so no visitor can lose work.
        return JSONResponse(
            {"status": "ok" if spaces.healthy else "unavailable"},
            status_code=200 if spaces.healthy else 503,
        )

    async def ready(request):
        ok = getattr(request.app.state, "ready", False) and not spaces.stopping
        return JSONResponse(
            {"status": "ready" if ok else "unavailable"}, status_code=200 if ok else 503
        )

    async def asset(request):
        content, kind = files[request.url.path]
        page = kind.startswith("text/html")
        return Response(
            content,
            media_type=kind,
            headers={"Cache-Control": "no-cache" if page else "public, max-age=300"},
        )

    def client_of(request) -> tuple[str, str]:
        """Return the address that counts towards start limits, and who supplied it."""
        keys = request.headers.getlist("x-distri-proxy-key")
        source = "proxy_refused" if keys else "direct"
        if settings.proxy_key and len(keys) == 1:
            expected = settings.proxy_key.get_secret_value().encode()
            if compare_digest(keys[0].encode("latin-1"), expected):
                # Several values join into one that is not an address.
                clients = ",".join(request.headers.getlist("x-distri-client"))
                return client_key(clients), "proxy"
        if settings.trust_forwarded:
            # Azure supplies only the last entry. Earlier ones come from the caller.
            forwarded = ",".join(request.headers.getlist("x-forwarded-for"))
            return client_key(forwarded.rsplit(",", 1)[-1]), source
        return client_key(request.client.host if request.client else ""), source

    def describe(token) -> dict:
        workspace = spaces.find(token)
        if workspace is None:
            reason = spaces.reason(token)
            result = (
                {"state": "ended", "reason": reason} if token else {"state": "none"}
            )
            return result | {"available": spaces.available}
        # Pages send `run` back, so a stale tab cannot act on a newer workspace.
        result = {
            "state": workspace.state,
            "mode": workspace.mode,
            "run": workspace.id,
        }
        if workspace.state == "ready":
            result |= workspace.details | {
                "actor": ACTOR,
                "operations": MANAGE,
                "warehouses": WAREHOUSES,
                "populated": workspace.mode == "interactive",
                "expires": workspace.expires,
                "idle_left": spaces.idle_left(workspace),
            }
        return result

    async def session(request):
        return JSONResponse(describe(request.cookies.get(cookie)))

    async def start(request):
        data = await read_command(request)
        if isinstance(data, Response):
            return data
        replace = data.get("replace")
        if data.get("mode") not in MODES or not (
            replace is None or (isinstance(replace, str) and replace)
        ):
            return problem(422, "INVALID_INPUT")
        client, source = client_of(request)
        try:
            _, token = await spaces.start(
                request.cookies.get(cookie),
                client,
                data["mode"],
                replace=replace,
            )
        except Refused as refusal:
            status = {
                "WORKSPACE_ACTIVE": 409,
                "WORKSPACE_CHANGED": 409,
                "TOO_MANY_STARTS": 429,
            }.get(refusal.code, 503)
            log.info(
                "start_refused",
                extra={"outcome": refusal.code, "client_source": source},
            )
            return problem(status, refusal.code, refusal.retry_after)
        if token:
            log.info("start_accepted", extra={"client_source": source})
        response = JSONResponse(
            describe(token or request.cookies.get(cookie)), status_code=202
        )
        if token:
            response.set_cookie(
                cookie,
                token,
                max_age=settings.session_seconds + 3600,
                path="/",
                secure=settings.secure,
                httponly=True,
                samesite="strict",
            )
        return response

    async def end(request):
        data = await read_command(request)
        if isinstance(data, Response):
            return data
        expected = data.get("workspace")
        if not isinstance(expected, str) or not expected:
            return problem(422, "INVALID_INPUT")
        if workspace := spaces.find(request.cookies.get(cookie)):
            if workspace.id != expected:
                return problem(409, "WORKSPACE_CHANGED")
            spaces.retire(workspace, "closed")
        # The cookie stays. It opens nothing now, and deleting it in a late response
        # could sign out a workspace started since.
        return JSONResponse({"state": "none"})

    async def business(request):
        started = time.monotonic()
        workspace = spaces.find(request.cookies.get(cookie))
        response = await forward(request, workspace)
        log.info(
            "business_request",
            extra={
                "request_id": response.headers.get("x-request-id"),
                "workspace": workspace.id if workspace else None,
                "method": request.method,
                # The resource name only. References are typed by visitors.
                "resource": request.path_params["path"].split("/")[0][:40],
                "http_status": response.status_code,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            },
        )
        return response

    async def forward(request, workspace):
        if workspace is None:
            return problem(401, "SESSION_ENDED")
        if request.headers.getlist("x-workspace") != [workspace.id]:
            # Exactly one match is required. Checked first, so a stale or unnamed
            # request cannot use or extend the current workspace.
            return problem(401, "WORKSPACE_CHANGED")
        if workspace.state != "ready":
            return problem(503, "WORKSPACE_PREPARING", 2)
        if not workspace.requests.take() or workspace.active >= WAITING_LIMIT:
            return problem(429, "TOO_MANY_REQUESTS", 2)
        if request.method == "POST":
            # A repeated key is a retry, so recovery still works at the limit.
            key = request.headers.get("idempotency-key", "")[:200]
            if (
                key not in workspace.writes
                and len(workspace.writes) >= settings.writes_per_workspace
            ):
                return problem(403, "WORKSPACE_LIMIT")
            workspace.writes.add(key)
        async with spaces.use(workspace):
            try:
                body = await read_body(request, BODY_LIMIT)
            except (TimeoutError, ClientDisconnect):
                return problem(408, "REQUEST_TIMEOUT")
            if body is None:
                return problem(413, "BODY_TOO_LARGE")
            headers = [h for h in request.headers.raw if h[0] in FORWARDED]
            headers.append(
                (b"authorization", workspace.issuer.authorization().encode())
            )
            target = request.scope["raw_path"]
            if query := request.scope["query_string"]:
                target += b"?" + query
            try:
                result = await request.app.state.client.request(
                    request.method,
                    httpx.URL(
                        scheme="http",
                        host="127.0.0.1",
                        port=workspace.port,
                        raw_path=target,
                    ),
                    headers=headers,
                    content=body,
                )
            except httpx.HTTPError as error:
                # The posting may have committed. The client keeps it for retry.
                log.warning(
                    "workspace_unreachable",
                    extra={"workspace": workspace.id, "error": type(error).__name__},
                )
                return problem(502, "RESULT_UNCONFIRMED")
        kept = {
            name: result.headers[name]
            for name in ("content-type", "x-request-id", "cache-control")
            if name in result.headers
        }
        return Response(result.content, result.status_code, headers=kept)

    app = Starlette(
        lifespan=lifespan,
        routes=[
            Route("/health/live", live),
            Route("/health/ready", ready),
            Route("/visitor/session", session, methods=["GET"]),
            Route("/visitor/session", start, methods=["POST"]),
            Route("/visitor/end", end, methods=["POST"]),
            Route(
                "/api/v1/businesses/{business}/{path:path}",
                business,
                methods=["GET", "POST"],
            ),
            *(Route(path, asset, methods=["GET"]) for path in files),
        ],
    )
    # Starlette would answer /demo/ with an absolute redirect naming the internal host.
    app.router.redirect_slashes = False
    app.add_middleware(Boundary, settings=settings)
    app.state.workspaces = spaces
    return app
