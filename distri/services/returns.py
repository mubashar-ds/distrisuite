"""Inspected physical returns. No purchase or selling prices in these queries."""

from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from distri.api import sales_contracts as c
from distri.api.auth import Access
from distri.api.errors import Problem
from distri.db.models import CustomerReturn, Sale, SaleLine
from distri.services import posting
from distri.services.sales import scoped


def eligibility(session: Session, access: Access, ref: str) -> c.Eligibility:
    # Join on the composite sold-line FK, including tenant and original line number.
    fields = (
        Sale.warehouse,
        SaleLine.line_no,
        SaleLine.sku,
        SaleLine.pack,
        SaleLine.packs,
        SaleLine.factor,
        SaleLine.units,
        SaleLine.batch,
        SaleLine.expires_on,
    )
    query = (
        select(
            *fields, func.coalesce(func.sum(CustomerReturn.units), 0).label("returned")
        )
        .select_from(Sale)
        .join(SaleLine)
        .outerjoin(CustomerReturn)
        .where(Sale.sale_ref == ref)
        .group_by(*fields)
        .order_by(SaleLine.line_no)
    )
    rows = session.execute(scoped(query, access)).all()
    if not rows:
        raise Problem(404, "NOT_FOUND")
    return c.Eligibility(
        sale_ref=ref,
        warehouse=rows[0].warehouse,
        lines=[
            c.ReturnableLine(
                line_no=row.line_no,
                sku=row.sku,
                pack=row.pack,
                packs=row.packs,
                factor=row.factor,
                batch=row.batch,
                expires_on=row.expires_on,
                sold_units=str(row.units),
                previously_returned_units=str(row.returned),
                remaining_returnable_units=str(row.units - int(row.returned)),
            )
            for row in rows
        ],
    )


def inspected(access):
    return scoped(
        select(
            CustomerReturn,
            Sale.warehouse,
            SaleLine.sku,
            SaleLine.batch,
            SaleLine.expires_on,
        )
        .select_from(Sale)
        .join(SaleLine)
        .join(CustomerReturn),
        access,
    )


def evidence(row) -> c.CustomerReturn:
    doc, warehouse, sku, batch, expires_on = row
    return c.CustomerReturn(
        return_ref=doc.return_ref,
        posted_at=doc.posted_at,
        sale_ref=doc.sale_ref,
        line_no=doc.line_no,
        warehouse=warehouse,
        sku=sku,
        batch=batch,
        expires_on=expires_on,
        returned_units=str(doc.units),
        damaged_units=str(doc.damaged),
        good_returned_units=str(doc.units - doc.damaged),
    )


def document(session: Session, access: Access, ref: str) -> c.CustomerReturn:
    row = session.execute(
        inspected(access).where(CustomerReturn.return_ref == ref)
    ).one_or_none()
    if row is None:
        raise Problem(404, "NOT_FOUND")
    return evidence(row)


def post(
    factory, access: Access, ref: str, command: c.Inspection, key: str, request_id: str
):
    business = access.business_id
    # The immutable business + sale reference fixes the original warehouse.
    fingerprint = posting.digest(
        "customer_return.v1", business, {"sale_ref": ref, **command.model_dump()}
    )

    def replay(session):
        # Check the requested target before revealing even a key conflict.
        if (
            session.scalar(
                scoped(select(Sale.warehouse), access).where(Sale.sale_ref == ref)
            )
            is None
        ):
            raise Problem(404, "NOT_FOUND")
        row = session.execute(
            inspected(access).where(CustomerReturn.request_key == key)
        ).one_or_none()
        if row is None:
            return None
        if row[0].actor != access.actor:
            raise Problem(403, "FORBIDDEN")
        if row[0].payload_hash != fingerprint:
            raise Problem(409, "IDEMPOTENCY_CONFLICT")
        return evidence(row)

    def write(session):
        sold = session.scalar(
            scoped(
                select(SaleLine.units).select_from(Sale).join(SaleLine), access
            ).where(Sale.sale_ref == ref, SaleLine.line_no == command.line_no)
        )
        if sold is None:
            raise Problem(422, "INVALID_SALE_LINE")
        units, damaged = int(command.returned_units), int(command.damaged_units)
        if damaged > units:
            raise Problem(422, "EXCESS_DAMAGE")
        # Bound the BIGINT insert. The database independently enforces the cumulative limit.
        if units > sold:
            raise Problem(409, "EXCESS_RETURN")
        session.execute(
            insert(CustomerReturn.__table__).values(
                business_id=business,
                sale_ref=ref,
                line_no=command.line_no,
                return_ref=command.return_ref,
                units=units,
                damaged=damaged,
                actor=access.actor,
                request_key=key,
                payload_hash=fingerprint,
            )
        )
        return document(session, access, command.return_ref)

    return posting.post(
        factory, request_id, table="customer_return", replay=replay, write=write
    )
