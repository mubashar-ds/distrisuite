"""Completed dispatches. The PostgreSQL withdrawal guard owns availability."""

from decimal import Decimal, localcontext

from pydantic import AwareDatetime, TypeAdapter
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from distri.api import sales_contracts as c
from distri.api.auth import Access
from distri.api.contracts import Code
from distri.api.errors import Problem
from distri.db.models import Sale, SaleLine, Warehouse
from distri.services import posting, projections
from distri.services.purchasing import validate_packaging

sale_cursor = TypeAdapter(tuple[AwareDatetime, Code])


def scoped(query, access, warehouse=None):
    if not access.grant.warehouses:
        raise Problem(404, "NOT_FOUND")
    return projections.scoped(query, Sale, access, warehouse, None)


def summaries(session, access, warehouse, sale_ref, start, end, after, limit):
    query = scoped(
        select(
            Sale.sale_ref,
            Sale.warehouse,
            Sale.posted_at,
            Sale.currency,
            Sale.line_count,
        ),
        access,
        warehouse,
    )
    if sale_ref:
        query = query.where(Sale.sale_ref == sale_ref)
    if start and end and start >= end:
        raise Problem(422, "INVALID_INTERVAL")
    if start:
        query = query.where(Sale.posted_at >= start)
    if end:
        query = query.where(Sale.posted_at < end)
    return projections.page(
        session,
        query,
        (Sale.posted_at, Sale.sale_ref),
        sale_cursor,
        after,
        limit,
        c.SaleSummary.model_validate,
    )


def document(session: Session, access: Access, ref: str) -> c.Sale:
    rows = session.execute(
        scoped(select(Sale, SaleLine).join(SaleLine), access)
        .where(Sale.sale_ref == ref)
        .order_by(SaleLine.line_no)
    ).all()
    if not rows:
        raise Problem(404, "NOT_FOUND")
    header = rows[0][0]
    if len(rows) != header.line_count:
        raise Problem(503, "INCOMPLETE_DOCUMENT")
    lines = []
    with localcontext() as ctx:
        # 19 generated unit digits, 12 price digits, four places, up to 200 lines.
        ctx.prec = 48
        total = Decimal(0)
        for _, line in rows:
            amount = line.units * line.unit_price
            total += amount
            lines.append(
                c.SoldLine(
                    line_no=line.line_no,
                    sku=line.sku,
                    pack=line.pack,
                    factor=line.factor,
                    packs=line.packs,
                    units=str(line.units),
                    batch=line.batch,
                    expires_on=line.expires_on,
                    unit_price=projections.money(line.unit_price),
                    line_value=projections.money(amount),
                )
            )
        return c.Sale(
            **c.SaleSummary.model_validate(header).model_dump(),
            lines=lines,
            total=projections.money(total),
        )


def digest(business, command: c.Dispatch):
    data = command.model_dump(mode="json")
    for item in data["lines"]:
        item["unit_price"] = projections.money(Decimal(item["unit_price"]))
    return posting.digest("sale.v1", business, data)


def post(factory, access: Access, command: c.Dispatch, key: str, request_id: str):
    if command.warehouse not in access.grant.warehouses:
        raise Problem(404, "NOT_FOUND")
    business = access.business_id
    fingerprint = digest(business, command)

    def replay(session):
        previous = session.scalar(
            scoped(select(Sale), access).where(Sale.request_key == key)
        )
        if previous is None:
            return None
        if previous.actor != access.actor:
            raise Problem(403, "FORBIDDEN")
        if previous.payload_hash != fingerprint:
            raise Problem(409, "IDEMPOTENCY_CONFLICT")
        return document(session, access, previous.sale_ref)

    def write(session):
        if session.get(Warehouse, (business, command.warehouse)) is None:
            raise Problem(404, "NOT_FOUND")
        validate_packaging(session, business, command.lines)
        session.execute(
            insert(Sale.__table__).values(
                business_id=business,
                sale_ref=command.sale_ref,
                warehouse=command.warehouse,
                currency=command.currency,
                line_count=len(command.lines),
                actor=access.actor,
                request_key=key,
                payload_hash=fingerprint,
            )
        )
        # Number in submitted order, acquire the guard's per-SKU locks in stable order.
        ordered = sorted(enumerate(command.lines, 1), key=lambda pair: pair[1].sku)
        session.execute(
            insert(SaleLine.__table__),
            [
                {
                    "business_id": business,
                    "sale_ref": command.sale_ref,
                    "line_no": number,
                    "sku": item.sku,
                    "pack": item.pack,
                    "factor": item.factor,
                    "packs": item.packs,
                    "batch": item.batch,
                    "expires_on": item.expires_on,
                    "unit_price": Decimal(item.unit_price),
                }
                for number, item in ordered
            ],
        )
        return document(session, access, command.sale_ref)

    return posting.post(factory, request_id, table="sale", replay=replay, write=write)
