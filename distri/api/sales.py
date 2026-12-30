"""Warehouse-scoped dispatches and inspected customer returns."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from distri.api import sales_contracts as c
from distri.api.auth import Access, require
from distri.api.contracts import Code, Page
from distri.api.errors import ErrorResponse, Problem
from distri.api.receiving import Cursor, Key, read
from distri.api.receiving_contracts import MovementTimestamp
from distri.api.routes import Limit, Sessions
from distri.services import returns, sales

router = APIRouter(
    prefix="/api/v1/businesses/{business_id}",
    tags=["Sales and inspected returns"],
    responses={
        status: {"model": ErrorResponse}
        for status in (400, 401, 403, 404, 409, 413, 422, 500, 503)
    },
)
Reader = Annotated[Access, Depends(require("sales:read"))]
Inspector = Annotated[Access, Depends(require("returns:post"))]


def submit(request, response, operation, *args):
    if len(request.headers.getlist("idempotency-key")) != 1:
        raise Problem(400, "AMBIGUOUS_KEY")
    result, created = operation(*args, request.state.request_id)
    if not created:
        response.status_code = 200
    return result


@router.post(
    "/sales",
    status_code=201,
    responses={200: {"model": c.Sale, "description": "Authorized replay"}},
)
def dispatch(
    command: c.Dispatch,
    key: Key,
    access: Annotated[Access, Depends(require("sales:post"))],
    factory: Sessions,
    request: Request,
    response: Response,
) -> c.Sale:
    """Dispatch sellable units from an assigned warehouse with sales:post. Prices are per base unit."""
    return submit(request, response, sales.post, factory, access, command, key)


@router.get("/sales")
def list_sales(
    access: Reader,
    factory: Sessions,
    warehouse: Code | None = None,
    sale_ref: Code | None = None,
    start: MovementTimestamp | None = None,
    end: MovementTimestamp | None = None,
    after: Cursor | None = None,
    limit: Limit = 50,
) -> Page[c.SaleSummary]:
    """List sales from assigned warehouses with sales:read.
    The start timestamp is inclusive and the end timestamp is exclusive."""
    return read(
        factory, sales.summaries, access, warehouse, sale_ref, start, end, after, limit
    )


@router.get("/sales/{ref}")
def sale(ref: Code, access: Reader, factory: Sessions) -> c.Sale:
    """Retrieve immutable dispatch evidence and selling prices with sales:read."""
    return read(factory, sales.document, access, ref)


@router.get("/sales/{ref}/returnable-lines")
def returnable_lines(ref: Code, access: Inspector, factory: Sessions) -> c.Eligibility:
    """Inspect sold and remaining units with returns:post. No prices or reservation."""
    return read(factory, returns.eligibility, access, ref)


@router.post(
    "/sales/{ref}/returns",
    status_code=201,
    responses={200: {"model": c.CustomerReturn, "description": "Authorized replay"}},
)
def inspect_return(
    ref: Code,
    command: c.Inspection,
    key: Key,
    access: Inspector,
    factory: Sessions,
    request: Request,
    response: Response,
) -> c.CustomerReturn:
    """Post inspected base units to the sale warehouse with returns:post. Damaged units are held."""
    return submit(request, response, returns.post, factory, access, ref, command, key)


@router.get("/returns/{ref}")
def customer_return(
    ref: Code,
    access: Annotated[Access, Depends(require("returns:read"))],
    factory: Sessions,
) -> c.CustomerReturn:
    """Retrieve original inspection evidence with returns:read in the assigned warehouse."""
    return read(factory, returns.document, access, ref)
