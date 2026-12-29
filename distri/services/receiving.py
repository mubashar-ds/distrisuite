"""Physical documents. b001 serializes receipts and closures per invoice."""

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from distri.api import receiving_contracts as c
from distri.api.auth import Access
from distri.api.contracts import ReceivingLine
from distri.api.errors import Problem
from distri.db import models as m
from distri.services import posting
from distri.services.purchasing import validate_packaging


def target(session: Session, access: Access, ref: str) -> c.ReceivingTarget:
    if not access.grant.warehouses:
        raise Problem(404, "NOT_FOUND")
    line = m.InvoiceLine
    rows = session.execute(
        select(line.line_no, line.sku, line.pack, line.factor, line.packs, line.units)
        .where(line.business_id == access.business_id, line.invoice_ref == ref)
        .order_by(line.line_no)
    ).all()
    if not rows:
        raise Problem(404, "NOT_FOUND")
    return c.ReceivingTarget(
        invoice_ref=ref,
        lines=[
            ReceivingLine(
                line_no=r.line_no,
                sku=r.sku,
                pack=r.pack,
                factor=r.factor,
                packs=r.packs,
                units=str(r.units),
            )
            for r in rows
        ],
    )


def scoped(access):
    return select(m.Receipt).where(
        m.Receipt.business_id == access.business_id,
        m.Receipt.warehouse.in_(access.grant.warehouses),
    )


def receipt(session: Session, access: Access, ref: str) -> c.Receipt:
    header = session.scalar(scoped(access).where(m.Receipt.receipt_ref == ref))
    if header is None:
        raise Problem(404, "NOT_FOUND")
    rows = session.scalars(
        select(m.ReceiptLine)
        .where(
            m.ReceiptLine.business_id == access.business_id,
            m.ReceiptLine.receipt_ref == ref,
        )
        .order_by(m.ReceiptLine.line_no)
    ).all()
    if len(rows) != header.line_count:
        raise Problem(503, "INCOMPLETE_DOCUMENT")
    return c.Receipt(
        receipt_ref=ref,
        invoice_ref=header.invoice_ref,
        warehouse=header.warehouse,
        posted_at=header.posted_at,
        lines=[
            c.ReceivedLine(
                line_no=r.line_no,
                invoice_line_no=r.invoice_line_no,
                sku=r.sku,
                pack=r.pack,
                packs=r.packs,
                factor=r.factor,
                units=str(r.units),
                damaged=str(r.damaged),
                sellable=str(r.units - r.damaged),
                held=str(r.damaged),
                batch=r.batch,
                expires_on=r.expires_on,
            )
            for r in rows
        ],
    )


def write_receipt(session, access, fields, command):
    business = access.business_id
    if not session.scalar(
        select(m.Warehouse.warehouse).where(
            m.Warehouse.business_id == business,
            m.Warehouse.warehouse == command.warehouse,
            m.Warehouse.warehouse.in_(access.grant.warehouses),
        )
    ):
        raise Problem(404, "NOT_FOUND")
    billed = target(session, access, fields["invoice_ref"])
    products = {line.line_no: line.sku for line in billed.lines}
    for line in command.lines:
        if products.get(line.invoice_line_no) != line.sku:
            raise Problem(422, "INVALID_INVOICE_LINE")
        if int(line.damaged) > line.packs * line.factor:
            raise Problem(422, "EXCESS_DAMAGE")
    validate_packaging(session, business, command.lines)
    session.execute(
        insert(m.Receipt.__table__).values(
            **fields,
            receipt_ref=command.receipt_ref,
            warehouse=command.warehouse,
            line_count=len(command.lines),
        )
    )
    session.execute(
        insert(m.ReceiptLine.__table__),
        [
            {
                "business_id": business,
                "receipt_ref": command.receipt_ref,
                "invoice_ref": fields["invoice_ref"],
                "line_no": i,
                "invoice_line_no": line.invoice_line_no,
                "sku": line.sku,
                "pack": line.pack,
                "factor": line.factor,
                "packs": line.packs,
                "damaged": int(line.damaged),
                "batch": line.batch,
                "expires_on": line.expires_on,
            }
            for i, line in enumerate(command.lines, 1)
        ],
    )
    return receipt(session, access, command.receipt_ref)


def write_closure(session, fields):
    if not session.scalar(
        select(m.PurchaseInvoice.invoice_ref).where(
            m.PurchaseInvoice.business_id == fields["business_id"],
            m.PurchaseInvoice.invoice_ref == fields["invoice_ref"],
        )
    ):
        raise Problem(404, "NOT_FOUND")
    stamp = session.scalar(
        insert(m.DeliveryClosure.__table__)
        .values(**fields)
        .returning(m.DeliveryClosure.posted_at)
    )
    return c.Closure(invoice_ref=fields["invoice_ref"], posted_at=stamp)


def post(
    factory,
    access: Access,
    ref: str,
    command: c.Delivery | c.Close,
    key: str,
    request_id: str,
):
    delivery = isinstance(command, c.Delivery)
    if delivery and command.warehouse not in access.grant.warehouses:
        raise Problem(404, "NOT_FOUND")
    model = m.Receipt if delivery else m.DeliveryClosure
    business = access.business_id
    fingerprint = posting.digest(
        model.__tablename__ + ".v1",
        business,
        {"invoice_ref": ref, **command.model_dump(mode="json")},
    )
    fields = {
        "business_id": business,
        "invoice_ref": ref,
        "actor": access.actor,
        "request_key": key,
        "payload_hash": fingerprint,
    }

    def replay(session):
        query = (
            scoped(access)
            if delivery
            else select(model).where(model.business_id == business)
        )
        previous = session.scalar(query.where(model.request_key == key))
        if previous is None:
            return None
        if previous.actor != access.actor:
            raise Problem(403, "FORBIDDEN")
        if previous.payload_hash != fingerprint:
            raise Problem(409, "IDEMPOTENCY_CONFLICT")
        if delivery:
            return receipt(session, access, previous.receipt_ref)
        return c.Closure(invoice_ref=ref, posted_at=previous.posted_at)

    def write(session):
        if delivery:
            return write_receipt(session, access, fields, command)
        return write_closure(session, fields)

    return posting.post(
        factory, request_id, table=model.__tablename__, replay=replay, write=write
    )
