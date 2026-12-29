"""Tenant-scoped business facts. Only Alembic creates database objects."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    MetaData,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

SCHEMA = {"schema": "distri"}
CODE = String(80)


def scoped_fk(
    target: str, *columns: str, name: str | None = None
) -> ForeignKeyConstraint:
    """Local and remote key names match, including the leading tenant key."""
    keys = ("business_id", *columns)
    return ForeignKeyConstraint(
        keys, [f"distri.{target}.{key}" for key in keys], name=name
    )


def nonblank(column: str) -> CheckConstraint:
    return CheckConstraint(f"btrim({column}) <> ''", name=f"{column}_present")


def currency_check() -> CheckConstraint:
    return CheckConstraint(
        "currency COLLATE \"C\" ~ '^[A-Z]{3}$'", name="currency_code"
    )


class Business(Base):
    __tablename__ = "business"
    __table_args__ = (nonblank("name"), nonblank("time_zone"), currency_check(), SCHEMA)

    business_id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str]
    time_zone: Mapped[str]
    currency: Mapped[str] = mapped_column(String(3))
    onboarding_hash: Mapped[str | None] = mapped_column(String(64), deferred=True)


class Scoped:
    business_id: Mapped[UUID] = mapped_column(primary_key=True, sort_order=-10)


class Catalogue(Scoped):
    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("distri.business.business_id"), primary_key=True, sort_order=-10
    )


class Warehouse(Catalogue, Base):
    __tablename__ = "warehouse"
    __table_args__ = (nonblank("warehouse"), nonblank("name"), SCHEMA)

    warehouse: Mapped[str] = mapped_column(CODE, primary_key=True)
    name: Mapped[str]


class Supplier(Catalogue, Base):
    __tablename__ = "supplier"
    __table_args__ = (nonblank("supplier"), nonblank("name"), SCHEMA)

    supplier: Mapped[str] = mapped_column(CODE, primary_key=True)
    name: Mapped[str]


class SKU(Catalogue, Base):
    """A product variant is the smallest independently stocked item."""

    __tablename__ = "sku"
    __table_args__ = (
        nonblank("sku"),
        nonblank("product_name"),
        nonblank("base_unit"),
        SCHEMA,
    )

    sku: Mapped[str] = mapped_column(CODE, primary_key=True)
    product_name: Mapped[str]
    base_unit: Mapped[str] = mapped_column(CODE)


class Packaging(Scoped, Base):
    __tablename__ = "packaging"
    __table_args__ = (
        scoped_fk("sku", "sku"),
        nonblank("pack"),
        CheckConstraint(
            "factor > 0 AND (pack <> 'each' OR factor = 1)", name="valid_factor"
        ),
        SCHEMA,
    )

    sku: Mapped[str] = mapped_column(CODE, primary_key=True)
    pack: Mapped[str] = mapped_column(CODE, primary_key=True)
    factor: Mapped[int] = mapped_column(primary_key=True)


class Posting(Scoped):
    """One request per document. The table identifies the operation."""

    request_key: Mapped[str] = mapped_column(String(128))
    payload_hash: Mapped[str] = mapped_column(String(64))
    actor: Mapped[str] = mapped_column(CODE)
    posted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


def posting_rules():
    return (
        UniqueConstraint("business_id", "request_key"),
        CheckConstraint(
            "request_key <> '' AND request_key = btrim(request_key)", name="request_key"
        ),
        CheckConstraint(
            "payload_hash COLLATE \"C\" ~ '^[0-9a-f]{64}$'", name="payload_hash"
        ),
        nonblank("actor"),
    )


class Document(Posting):
    """Contiguous line numbers and a deferred count seal each posting at commit."""

    line_count: Mapped[int]


def document_rules():
    return (*posting_rules(), CheckConstraint("line_count > 0", name="line_count"))


class PurchaseInvoice(Document, Base):
    __tablename__ = "purchase_invoice"
    __table_args__ = (
        *document_rules(),
        nonblank("invoice_ref"),
        currency_check(),
        scoped_fk("supplier", "supplier"),
        Index(None, "business_id", "supplier"),
        SCHEMA,
    )

    invoice_ref: Mapped[str] = mapped_column(CODE, primary_key=True)
    supplier: Mapped[str] = mapped_column(CODE)
    currency: Mapped[str] = mapped_column(String(3))


class PackedLine(Scoped):
    line_no: Mapped[int] = mapped_column(primary_key=True, sort_order=1)
    sku: Mapped[str] = mapped_column(CODE)
    pack: Mapped[str] = mapped_column(CODE)
    factor: Mapped[int]
    packs: Mapped[int]
    units: Mapped[int] = mapped_column(
        BigInteger, Computed("CAST(packs AS bigint) * factor", persisted=True)
    )


def pack_rules():
    return (
        scoped_fk("packaging", "sku", "pack", "factor"),
        CheckConstraint("line_no > 0 AND packs > 0", name="positive_line"),
    )


def price_check() -> CheckConstraint:
    # Unconstrained NUMERIC lets us reject excess precision before rounding.
    return CheckConstraint(
        "unit_price >= 0 AND unit_price < 1000000000000 AND unit_price = trunc(unit_price, 4)",
        name="base_price",
    )


class InvoiceLine(PackedLine, Base):
    __tablename__ = "invoice_line"
    __table_args__ = (
        *pack_rules(),
        price_check(),
        scoped_fk("purchase_invoice", "invoice_ref"),
        UniqueConstraint("business_id", "invoice_ref", "line_no", "sku"),
        SCHEMA,
    )

    invoice_ref: Mapped[str] = mapped_column(CODE, primary_key=True)
    unit_price: Mapped[Decimal] = mapped_column(Numeric())


class Receipt(Document, Base):
    __tablename__ = "receipt"
    __table_args__ = (
        *document_rules(),
        nonblank("receipt_ref"),
        scoped_fk("purchase_invoice", "invoice_ref"),
        scoped_fk("warehouse", "warehouse"),
        UniqueConstraint("business_id", "receipt_ref", "invoice_ref"),
        Index(None, "business_id", "invoice_ref"),
        SCHEMA,
    )

    receipt_ref: Mapped[str] = mapped_column(CODE, primary_key=True)
    invoice_ref: Mapped[str] = mapped_column(CODE)
    warehouse: Mapped[str] = mapped_column(CODE)


class Lot:
    batch: Mapped[str | None] = mapped_column(CODE)
    expires_on: Mapped[date | None]


class ReceiptLine(PackedLine, Lot, Base):
    __tablename__ = "receipt_line"
    __table_args__ = (
        *pack_rules(),
        scoped_fk(
            "receipt", "receipt_ref", "invoice_ref", name="fk_receipt_line_document"
        ),
        ForeignKeyConstraint(
            ["business_id", "invoice_ref", "invoice_line_no", "sku"],
            [
                f"distri.invoice_line.{key}"
                for key in ("business_id", "invoice_ref", "line_no", "sku")
            ],
            name="fk_receipt_line_billed_sku",
        ),
        CheckConstraint("damaged BETWEEN 0 AND units", name="damage"),
        Index(None, "business_id", "invoice_ref", "invoice_line_no"),
        SCHEMA,
    )

    receipt_ref: Mapped[str] = mapped_column(CODE, primary_key=True)
    invoice_ref: Mapped[str] = mapped_column(CODE)
    invoice_line_no: Mapped[int]
    damaged: Mapped[int] = mapped_column(BigInteger)


class DeliveryClosure(Posting, Base):
    __tablename__ = "delivery_closure"
    __table_args__ = (
        *posting_rules(),
        scoped_fk("purchase_invoice", "invoice_ref"),
        SCHEMA,
    )

    invoice_ref: Mapped[str] = mapped_column(CODE, primary_key=True)


class Sale(Document, Base):
    __tablename__ = "sale"
    __table_args__ = (
        *document_rules(),
        nonblank("sale_ref"),
        currency_check(),
        scoped_fk("warehouse", "warehouse"),
        Index(None, "business_id", "warehouse"),
        SCHEMA,
    )

    sale_ref: Mapped[str] = mapped_column(CODE, primary_key=True)
    warehouse: Mapped[str] = mapped_column(CODE)
    currency: Mapped[str] = mapped_column(String(3))


class SaleLine(PackedLine, Lot, Base):
    __tablename__ = "sale_line"
    __table_args__ = (
        *pack_rules(),
        price_check(),
        scoped_fk("sale", "sale_ref"),
        Index(None, "business_id", "sku"),
        SCHEMA,
    )

    sale_ref: Mapped[str] = mapped_column(CODE, primary_key=True)
    unit_price: Mapped[Decimal] = mapped_column(Numeric())


class CustomerReturn(Posting, Base):
    """One inspected return against one sold line, in base units."""

    __tablename__ = "customer_return"
    __table_args__ = (
        *posting_rules(),
        nonblank("return_ref"),
        scoped_fk("sale_line", "sale_ref", "line_no"),
        CheckConstraint("units > 0 AND damaged BETWEEN 0 AND units", name="inspection"),
        Index(None, "business_id", "sale_ref", "line_no"),
        SCHEMA,
    )

    return_ref: Mapped[str] = mapped_column(CODE, primary_key=True)
    sale_ref: Mapped[str] = mapped_column(CODE)
    line_no: Mapped[int]
    units: Mapped[int] = mapped_column(BigInteger)
    damaged: Mapped[int] = mapped_column(BigInteger)


class OpeningStock(Posting, Lot, Base):
    __tablename__ = "opening_stock"
    __table_args__ = (
        *posting_rules(),
        nonblank("opening_ref"),
        scoped_fk("warehouse", "warehouse"),
        scoped_fk("sku", "sku"),
        CheckConstraint("units > 0", name="positive_units"),
        Index(None, "business_id", "warehouse", "sku"),
        SCHEMA,
    )

    opening_ref: Mapped[str] = mapped_column(CODE, primary_key=True)
    warehouse: Mapped[str] = mapped_column(CODE)
    sku: Mapped[str] = mapped_column(CODE)
    units: Mapped[int] = mapped_column(BigInteger)


class Projection(Base):
    """Read-only ORM identities. Exclude views from table autogeneration."""

    __abstract__ = True
    metadata = MetaData(naming_convention=Base.metadata.naming_convention)
    __table_args__ = SCHEMA
    business_id: Mapped[UUID] = mapped_column(primary_key=True, sort_order=-10)


class InventoryMovement(Projection, Lot):
    __tablename__ = "inventory_movement"

    kind: Mapped[str] = mapped_column(primary_key=True)
    source_ref: Mapped[str] = mapped_column(CODE, primary_key=True)
    line_no: Mapped[int] = mapped_column(primary_key=True)
    warehouse: Mapped[str]
    sku: Mapped[str]
    sellable_delta: Mapped[int] = mapped_column(BigInteger)
    held_delta: Mapped[int] = mapped_column(BigInteger)
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor: Mapped[str]
    request_key: Mapped[str]


class StockBalance(Projection):
    __tablename__ = "stock_balance"

    warehouse: Mapped[str] = mapped_column(CODE, primary_key=True)
    sku: Mapped[str] = mapped_column(CODE, primary_key=True)
    sellable: Mapped[Decimal] = mapped_column(Numeric())
    held: Mapped[Decimal] = mapped_column(Numeric())
    on_site: Mapped[Decimal] = mapped_column(Numeric())


class SupplierDiscrepancy(Projection):
    __tablename__ = "supplier_discrepancy"

    invoice_ref: Mapped[str] = mapped_column(CODE, primary_key=True)
    line_no: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str]
    supplier: Mapped[str]
    currency: Mapped[str]
    unit_price: Mapped[Decimal] = mapped_column(Numeric())
    billed: Mapped[int] = mapped_column(BigInteger)
    received: Mapped[Decimal] = mapped_column(Numeric())
    damaged: Mapped[Decimal] = mapped_column(Numeric())
    closed: Mapped[bool]
    shortage: Mapped[Decimal] = mapped_column(Numeric())
    amount: Mapped[Decimal] = mapped_column(Numeric())
