"""Warehouse receiving and business-wide reconciliation operations."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy.exc import SQLAlchemyError

from distri.api import receiving_contracts as c
from distri.api.auth import Access, require
from distri.api.contracts import Code, Currency, Page
from distri.api.errors import ErrorResponse, Problem
from distri.api.routes import Limit, Sessions
from distri.services import projections, receiving

router = APIRouter(
    prefix="/api/v1/businesses/{business_id}",
    tags=["Receiving and reconciliation"],
    responses={
        status: {"model": ErrorResponse}
        for status in (400, 401, 403, 404, 409, 413, 422, 500, 503)
    },
)
Cursor = Annotated[str, Query(min_length=1, max_length=400)]
Key = Annotated[
    str, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9._:-]{1,128}$")
]
Receiver = Annotated[Access, Depends(require("receipts:post"))]
Reviewer = Annotated[Access, Depends(require("reconciliation:read"))]


def read(factory, operation, *args):
    try:
        with factory.begin() as session:
            return operation(session, *args)
    except SQLAlchemyError:
        raise Problem(503, "DATABASE_UNAVAILABLE") from None


def submit(factory, access, ref, command, key, request, response):
    if len(request.headers.getlist("idempotency-key")) != 1:
        raise Problem(400, "AMBIGUOUS_KEY")
    result, created = receiving.post(
        factory, access, ref, command, key, request.state.request_id
    )
    if not created:
        response.status_code = 200
    return result


@router.get("/purchase-invoices/{ref}/receiving-lines")
def target(ref: Code, access: Receiver, factory: Sessions) -> c.ReceivingTarget:
    """Identify billed lines with receipts:post and a warehouse assignment. Prices are excluded."""
    return read(factory, receiving.target, access, ref)


@router.post(
    "/purchase-invoices/{ref}/receipts",
    status_code=201,
    responses={200: {"model": c.Receipt, "description": "Authorized replay"}},
)
def receive(
    ref: Code,
    command: c.Delivery,
    key: Key,
    access: Receiver,
    factory: Sessions,
    request: Request,
    response: Response,
) -> c.Receipt:
    """Post to an assigned warehouse with receipts:post. Damage is in base units."""
    return submit(factory, access, ref, command, key, request, response)


@router.get("/receipts/{ref}")
def receipt(
    ref: Code,
    access: Annotated[Access, Depends(require("receipts:read"))],
    factory: Sessions,
) -> c.Receipt:
    """Retrieve immutable receipt evidence with receipts:read in the assigned warehouse."""
    return read(factory, receiving.receipt, access, ref)


@router.post(
    "/purchase-invoices/{ref}/closure",
    status_code=201,
    responses={200: {"model": c.Closure, "description": "Authorized replay"}},
)
def close(
    ref: Code,
    command: c.Close,
    key: Key,
    access: Annotated[Access, Depends(require("deliveries:close"))],
    factory: Sessions,
    request: Request,
    response: Response,
) -> c.Closure:
    """Send {} with business-wide deliveries:close. Missing goods become confirmed shortages."""
    return submit(factory, access, ref, command, key, request, response)


@router.get("/purchase-invoices/{ref}/reconciliation")
def reconcile(ref: Code, access: Reviewer, factory: Sessions) -> c.Reconciliation:
    """Business-wide reconciliation:read. Inbound damage counts immediately. Shortages require closure."""
    return read(factory, projections.reconciliation, access, ref)


@router.get("/inventory/balances")
def balances(
    access: Annotated[Access, Depends(require("inventory:read"))],
    factory: Sessions,
    warehouse: Code | None = None,
    sku: Code | None = None,
    after: Cursor | None = None,
    limit: Limit = 50,
) -> Page[c.Balance]:
    """Assigned warehouses with inventory:read. No row before the first movement."""
    return read(factory, projections.balances, access, warehouse, sku, after, limit)


@router.get("/inventory/movements")
def movements(
    access: Annotated[Access, Depends(require("movements:read"))],
    factory: Sessions,
    warehouse: Code | None = None,
    sku: Code | None = None,
    kind: c.Kind | None = None,
    start: c.MovementTimestamp | None = None,
    end: c.MovementTimestamp | None = None,
    after: Cursor | None = None,
    limit: Limit = 50,
) -> Page[c.Movement]:
    """Assigned warehouses with movements:read. Inclusive start, exclusive end.

    Use YYYY-MM-DDTHH:MM:SS with optional fractional seconds (1–6 digits)
    and Z or an explicit ±HH:MM offset. URL-encode plus signs as %2B.
    """
    return read(
        factory,
        projections.movements,
        access,
        warehouse,
        sku,
        kind,
        start,
        end,
        after,
        limit,
    )


@router.get("/supplier-discrepancies")
def report(
    access: Reviewer,
    factory: Sessions,
    supplier: Code | None = None,
    invoice_ref: Code | None = None,
    sku: Code | None = None,
    closed: bool | None = None,
    currency: Currency | None = None,
    positive: bool | None = None,
    after: Cursor | None = None,
    limit: Limit = 50,
) -> Page[c.ReportLine]:
    """One row per billed line with reconciliation:read. Filtered supplier/currency totals repeat across pages. Potential exposure only."""
    return read(
        factory,
        projections.discrepancies,
        access,
        supplier,
        invoice_ref,
        sku,
        closed,
        currency,
        positive,
        after,
        limit,
    )
