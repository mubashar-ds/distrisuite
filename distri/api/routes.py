"""Authorized catalogue and purchase operations."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy import select, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from distri.api import contracts as c
from distri.api.auth import Access, require
from distri.api.errors import ErrorResponse, Problem
from distri.api.runtime import sessions
from distri.db import models as m
from distri.services import purchasing

router = APIRouter(
    prefix="/api/v1/businesses/{business_id}",
    tags=["Purchasing"],
    responses={
        status: {"model": ErrorResponse}
        for status in (400, 401, 403, 404, 409, 413, 422, 500, 503)
    },
)
Sessions = Annotated[sessionmaker, Depends(sessions)]
Limit = Annotated[int, Query(ge=1, le=200)]


def page(factory, statement, limit, model, cursor, *, parent_sku=None):
    try:
        with factory.begin() as session:
            if parent_sku is not None and session.get(m.SKU, parent_sku) is None:
                raise Problem(404, "NOT_FOUND")
            rows = session.scalars(statement.limit(limit + 1)).all()
            items = [model.model_validate(row) for row in rows[:limit]]
            return c.Page[model](
                items=items,
                next_cursor=cursor(items[-1]) if len(rows) > limit else None,
            )
    except SQLAlchemyError:
        raise Problem(503, "DATABASE_UNAVAILABLE") from None


@router.get("/warehouses")
def warehouses(
    access: Annotated[Access, Depends(require("warehouses:read"))],
    factory: Sessions,
    warehouse: c.Code | None = None,
    after: c.Code | None = None,
    limit: Limit = 50,
) -> c.Page[c.Warehouse]:
    """List only assigned warehouses in this business."""
    if warehouse is not None and warehouse not in access.grant.warehouses:
        raise Problem(404, "NOT_FOUND")
    code = m.Warehouse.warehouse
    stmt = select(m.Warehouse).where(
        m.Warehouse.business_id == access.business_id, code.in_(access.grant.warehouses)
    )
    if warehouse:
        stmt = stmt.where(code == warehouse)
    if after:
        stmt = stmt.where(code > after)
    return page(factory, stmt.order_by(code), limit, c.Warehouse, lambda w: w.warehouse)


@router.get("/suppliers")
def suppliers(
    access: Annotated[Access, Depends(require("suppliers:read"))],
    factory: Sessions,
    after: c.Code | None = None,
    limit: Limit = 50,
) -> c.Page[c.Supplier]:
    """List supplier codes and names with suppliers:read."""
    code = m.Supplier.supplier
    stmt = select(m.Supplier).where(m.Supplier.business_id == access.business_id)
    if after:
        stmt = stmt.where(code > after)
    return page(factory, stmt.order_by(code), limit, c.Supplier, lambda s: s.supplier)


@router.get("/skus")
def skus(
    access: Annotated[Access, Depends(require("skus:read"))],
    factory: Sessions,
    after: c.Code | None = None,
    limit: Limit = 50,
) -> c.Page[c.Product]:
    """List stock codes, names and base units with skus:read."""
    code = m.SKU.sku
    stmt = select(m.SKU).where(m.SKU.business_id == access.business_id)
    if after:
        stmt = stmt.where(code > after)
    return page(factory, stmt.order_by(code), limit, c.Product, lambda p: p.sku)


@router.get("/skus/{sku}/packaging")
def packaging(
    sku: c.Code,
    access: Annotated[Access, Depends(require("packaging:read"))],
    factory: Sessions,
    after: Annotated[
        str | None, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}~[1-9][0-9]{0,9}$")
    ] = None,
    limit: Limit = 50,
) -> c.Page[c.Packaging]:
    """List exact pack versions with packaging:read. Pass next_cursor as after."""
    pack, factor = m.Packaging.pack, m.Packaging.factor
    stmt = select(m.Packaging).where(
        m.Packaging.business_id == access.business_id, m.Packaging.sku == sku
    )
    if after:
        name, size = after.split("~")
        if int(size) > 2147483647:
            raise Problem(422, "INVALID_CURSOR")
        stmt = stmt.where(tuple_(pack, factor) > (name, int(size)))
    return page(
        factory,
        stmt.order_by(pack, factor),
        limit,
        c.Packaging,
        lambda p: f"{p.pack}~{p.factor}",
        parent_sku=(access.business_id, sku),
    )


@router.get("/purchase-invoices")
def invoices(
    access: Annotated[Access, Depends(require("invoices:read"))],
    factory: Sessions,
    after: c.Code | None = None,
    limit: Limit = 50,
) -> c.Page[c.Summary]:
    """Return business-wide invoice headers in reference order."""
    ref = m.PurchaseInvoice.invoice_ref
    stmt = select(m.PurchaseInvoice).where(
        m.PurchaseInvoice.business_id == access.business_id
    )
    if after:
        stmt = stmt.where(ref > after)
    return page(factory, stmt.order_by(ref), limit, c.Summary, lambda h: h.invoice_ref)


@router.get("/purchase-invoices/{ref}")
def invoice(
    ref: c.Code,
    access: Annotated[Access, Depends(require("invoices:read"))],
    factory: Sessions,
) -> c.Invoice:
    """Retrieve an immutable purchase document with prices per base unit."""
    return purchasing.retrieve(factory, access.business_id, ref)


@router.post(
    "/purchase-invoices",
    status_code=201,
    responses={200: {"model": c.Invoice, "description": "Identical authorized replay"}},
)
def record_invoice(
    command: c.Purchase,
    access: Annotated[Access, Depends(require("invoices:post"))],
    factory: Sessions,
    request: Request,
    response: Response,
    key: Annotated[
        str, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9._:-]{1,128}$")
    ],
) -> c.Invoice:
    """Record a complete invoice with invoices:post. Billing never posts inventory.

    Repeat the same request with the original key after a lost response.
    Changed data or duplicate document references cause a conflict.
    """
    if len(request.headers.getlist("idempotency-key")) != 1:
        raise Problem(400, "AMBIGUOUS_KEY")
    result, created = purchasing.post(
        factory, access, command, key, request.state.request_id
    )
    if not created:
        response.status_code = 200
    return result
