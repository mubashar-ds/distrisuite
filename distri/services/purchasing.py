"""Complete, immutable purchase documents. Each attempt owns its transaction."""

from decimal import Decimal, localcontext
from uuid import UUID

from sqlalchemy import insert, select, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from distri.api.auth import Access
from distri.api.contracts import BilledLine, Invoice, Purchase
from distri.api.errors import Problem
from distri.db.models import InvoiceLine, Packaging, PurchaseInvoice, Supplier
from distri.services import posting


def digest(business: UUID, command: Purchase) -> str:
    payload = command.model_dump()
    for line in payload["lines"]:
        line["unit_price"] = format(Decimal(line["unit_price"]), ".4f")
    return posting.digest("purchase.v1", business, payload)


def document(session: Session, business: UUID, ref: str) -> Invoice:
    header = session.get(PurchaseInvoice, (business, ref))
    if header is None:
        raise Problem(404, "NOT_FOUND")
    rows = session.scalars(
        select(InvoiceLine)
        .where(InvoiceLine.business_id == business, InvoiceLine.invoice_ref == ref)
        .order_by(InvoiceLine.line_no)
    )
    lines = []
    # 19 unit digits, 12 price digits, four decimals and up to 200 lines.
    with localcontext() as context:
        context.prec = 48
        total = Decimal(0)
        for row in rows:
            total += row.units * row.unit_price
            lines.append(
                BilledLine(
                    line_no=row.line_no,
                    sku=row.sku,
                    pack=row.pack,
                    factor=row.factor,
                    packs=row.packs,
                    units=str(row.units),
                    unit_price=format(row.unit_price, ".4f"),
                )
            )
        if len(lines) != header.line_count:
            raise Problem(503, "INCOMPLETE_DOCUMENT")
        return Invoice(
            invoice_ref=ref,
            supplier=header.supplier,
            currency=header.currency,
            posted_at=header.posted_at,
            line_count=header.line_count,
            lines=lines,
            total=format(total, ".4f"),
        )


def retrieve(factory: sessionmaker, business: UUID, ref: str) -> Invoice:
    try:
        with factory.begin() as session:
            return document(session, business, ref)
    except SQLAlchemyError:
        raise Problem(503, "DATABASE_UNAVAILABLE") from None


def replay(
    session: Session, access: Access, key: str, fingerprint: str
) -> Invoice | None:
    previous = session.scalar(
        select(PurchaseInvoice).where(
            PurchaseInvoice.business_id == access.business_id,
            PurchaseInvoice.request_key == key,
        )
    )
    if previous is None:
        return None
    if previous.actor != access.actor:
        raise Problem(403, "FORBIDDEN")
    if previous.payload_hash != fingerprint:
        raise Problem(409, "IDEMPOTENCY_CONFLICT")
    return document(session, access.business_id, previous.invoice_ref)


def validate_packaging(session, business, lines):
    packages = {(line.sku, line.pack, line.factor) for line in lines}
    fields = (Packaging.sku, Packaging.pack, Packaging.factor)
    matches = session.execute(
        select(*fields).where(
            Packaging.business_id == business, tuple_(*fields).in_(packages)
        )
    )
    if {tuple(row) for row in matches} != packages:
        raise Problem(422, "INVALID_PACKAGING")


def write(
    session: Session, access: Access, command: Purchase, key: str, fingerprint: str
) -> Invoice:
    business = access.business_id
    if session.get(Supplier, (business, command.supplier)) is None:
        raise Problem(422, "INVALID_SUPPLIER")
    validate_packaging(session, business, command.lines)
    session.execute(
        insert(PurchaseInvoice.__table__).values(
            business_id=business,
            invoice_ref=command.invoice_ref,
            supplier=command.supplier,
            currency=command.currency,
            line_count=len(command.lines),
            actor=access.actor,
            request_key=key,
            payload_hash=fingerprint,
        )
    )
    session.execute(
        insert(InvoiceLine.__table__),
        [
            {
                "business_id": business,
                "invoice_ref": command.invoice_ref,
                "line_no": index,
                "sku": line.sku,
                "pack": line.pack,
                "packs": line.packs,
                "factor": line.factor,
                "unit_price": Decimal(line.unit_price),
            }
            for index, line in enumerate(command.lines, 1)
        ],
    )
    # Read generated quantities and timestamp through the same path as a replay.
    return document(session, business, command.invoice_ref)


def post(
    factory: sessionmaker, access: Access, command: Purchase, key: str, request_id: str
) -> tuple[Invoice, bool]:
    fingerprint = digest(access.business_id, command)
    return posting.post(
        factory,
        request_id,
        table="purchase_invoice",
        replay=lambda session: replay(session, access, key, fingerprint),
        write=lambda session: write(session, access, command, key, fingerprint),
    )
