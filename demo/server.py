"""Local-only front end and issuer. Never imported by the normal application."""

import json
import os
import secrets
import time
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select, true

from distri.api import receiving, routes, sales
from distri.api.auth import Access, require
from distri.api.contracts import Code
from distri.api.errors import install_errors
from distri.api.receiving_contracts import Movement
from distri.api.runtime import Database, lifespan
from distri.db.models import InventoryMovement, SupplierDiscrepancy
from distri.main import VERSION, liveness, readiness
from distri.services.projections import money, scoped
from integration.identities import Identities

HOST = "127.0.0.1"
PORT = 8071
ORIGIN = f"http://{HOST}:{PORT}"
CODE_RULE = "Use 8–64 visible ASCII characters without spaces."

READ = ["warehouses:read", "skus:read", "inventory:read", "movements:read"]
MANAGE = READ + [
    "suppliers:read",
    "packaging:read",
    "invoices:read",
    "invoices:post",
    "receipts:read",
    "receipts:post",
    "deliveries:close",
    "reconciliation:read",
    "sales:read",
    "sales:post",
    "returns:read",
    "returns:post",
]


def valid_code(value: object) -> bool:
    return (
        isinstance(value, str)
        and 8 <= len(value) <= 64
        and all("!" <= char <= "~" for char in value)
    )


def totals(session, access, warehouse, sku):
    """One statement snapshot. Never multiply movements by discrepancy lines."""
    m = InventoryMovement
    stock = scoped(
        select(
            func.sum(m.sellable_delta).label("sellable"),
            func.sum(m.held_delta).label("held"),
            func.sum(m.held_delta).filter(m.kind == "receipt").label("supplier"),
            func.sum(m.held_delta).filter(m.kind == "return").label("customer"),
        ),
        m,
        access,
        warehouse,
        sku,
    ).subquery()
    query = select(stock)
    # Invoices are business-wide. Never present these as warehouse figures.
    financial = "reconciliation:read" in access.grant.operations and not (
        warehouse or sku
    )
    if financial:
        d = SupplierDiscrepancy
        report = (
            select(
                d.currency,
                func.sum(d.amount).label("exposure"),
                func.sum(d.damaged * d.unit_price).label("damage_value"),
                func.sum(d.shortage * d.unit_price).label("shortage_value"),
                func.sum(d.damaged).label("damaged"),
                func.sum(d.shortage).label("missing"),
                func.sum(d.billed - d.received).filter(~d.closed).label("outstanding"),
            )
            .where(d.business_id == access.business_id)
            .group_by(d.currency)
            .subquery()
        )
        query = (
            select(stock, report).outerjoin(report, true()).order_by(report.c.currency)
        )
    rows = session.execute(query).all()
    row = rows[0]
    sellable, held = int(row.sellable or 0), int(row.held or 0)
    supplier, customer = int(row.supplier or 0), int(row.customer or 0)
    result = {
        "sellable": str(sellable),
        "held": str(held),
        "on_site": str(sellable + held),
        "held_by_source": {
            "supplier": str(supplier),
            "customer": str(customer),
            "other": str(held - supplier - customer),
        },
    }
    if financial:
        for field in ("exposure", "damage_value", "shortage_value"):
            result[field] = {
                r.currency: money(getattr(r, field)) for r in rows if r.currency
            }
        for field in ("damaged", "missing", "outstanding"):
            result[field] = str(sum(int(getattr(r, field) or 0) for r in rows))
    return result


def recent(session, access):
    m = InventoryMovement
    query = (
        scoped(select(m), m, access, None, None)
        .order_by(
            m.posted_at.desc(), m.kind.desc(), m.source_ref.desc(), m.line_no.desc()
        )
        .limit(5)
    )
    return [
        Movement(
            kind=row.kind,
            source_ref=row.source_ref,
            line_no=row.line_no,
            warehouse=row.warehouse,
            sku=row.sku,
            batch=row.batch,
            expires_on=row.expires_on,
            posted_at=row.posted_at,
            sellable_delta=str(row.sellable_delta),
            held_delta=str(row.held_delta),
        )
        for row in session.scalars(query)
    ]


def add_operations(app):
    """Business routes shared by the local demo and each hosted workspace process."""
    app.state.database = Database()
    install_errors(app)
    for module in (routes, receiving, sales):
        app.include_router(module.router)

    @app.get("/api/v1/businesses/{business_id}/overview")
    def overview(
        access: Annotated[Access, Depends(require("inventory:read"))],
        factory: routes.Sessions,
        warehouse: Code | None = None,
        sku: Code | None = None,
    ):
        return receiving.read(factory, totals, access, warehouse, sku)

    @app.get("/api/v1/businesses/{business_id}/recent-movements")
    def activity(
        access: Annotated[Access, Depends(require("movements:read"))],
        factory: routes.Sessions,
    ) -> list[Movement]:
        return receiving.read(factory, recent, access)


def create_demo(business, code, viewer=False, *, populated=False):
    if not valid_code(code):
        raise ValueError(CODE_RULE)
    run = secrets.token_hex(16)
    operations = READ if viewer else MANAGE
    actor = "observer" if viewer else "manager"
    grant = {"operations": operations, "warehouses": ["A"] if viewer else ["A", "B"]}
    issuer = Identities(business.business_id, business.business_id)
    issuer.policy["subjects"] = {
        actor: {"actor": actor, "businesses": {str(business.business_id): grant}}
    }
    os.environ.update(issuer.environment)
    app = FastAPI(
        version=VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    add_operations(app)
    app.get("/health/live")(liveness)
    app.get("/health/ready", response_model=None)(readiness)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if (
            request.headers.getlist("host") != [f"{HOST}:{PORT}"]
            or request.headers.get("origin", ORIGIN) != ORIGIN
        ):
            return Response(status_code=403)
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY",
                "Cross-Origin-Resource-Policy": "same-origin",
            }
        )
        return response

    next_try = 0.0

    @app.post("/session")
    async def login(request: Request):
        nonlocal next_try
        if (
            request.headers.getlist("origin") != [ORIGIN]
            or request.headers.get("content-type") != "application/json"
        ):
            return Response(status_code=403)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 1024:
                return Response(status_code=413)
        if time.monotonic() < next_try:
            return Response(status_code=429)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            return Response(status_code=400)
        supplied = data.get("code") if isinstance(data, dict) else None
        if not valid_code(supplied) or not secrets.compare_digest(supplied, code):
            next_try = time.monotonic() + 2
            return Response(status_code=401)
        expires = int(time.time()) + 3600
        return {
            "run": run,
            "warehouses": grant["warehouses"],
            "expires": expires,
            "time_zone": business.time_zone,
            "populated": populated,
            "token": issuer.headers(actor, exp=expires)["Authorization"].removeprefix(
                "Bearer "
            ),
            "actor": actor,
            "operations": operations,
            "business": str(business.business_id),
            "name": business.name,
        }

    assets = Path(__file__).resolve().parents[1] / "web" / "operations"
    app.mount("/", StaticFiles(directory=assets, html=True))
    return app
