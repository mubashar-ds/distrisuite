"""Receiving evidence and read-only stock and supplier projections."""

import re
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BeforeValidator, ConfigDict, Field, field_validator

from distri.api.contracts import Code, Contract, Count, Quantity, ReceivingLine

Kind = Literal["opening", "receipt", "sale", "return"]
Delta = Annotated[str, Field(pattern=r"^(0|-?[1-9][0-9]*)$")]
Money = Annotated[str, Field(pattern=r"^[0-9]+\.[0-9]{4}$")]


def movement_timestamp(value: object) -> str:
    # AwareDatetime also accepts epoch strings. Check the wire format first,
    # then let it validate the calendar date, clock time and UTC offset.
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})",
        value,
    ):
        raise ValueError("Expected an ISO date-time with a UTC offset")
    return value


MovementTimestamp = Annotated[AwareDatetime, BeforeValidator(movement_timestamp)]


class ReceivingTarget(Contract):
    invoice_ref: str
    lines: list[ReceivingLine]


class Lot(Contract):
    batch: Code | None = None
    expires_on: date | None = None

    @field_validator("expires_on", mode="before")
    @classmethod
    def iso_date(cls, v):
        if (
            v is not None
            and not isinstance(v, date)
            and (not isinstance(v, str) or len(v) != 10 or v[4] != "-" or v[7] != "-")
        ):
            raise ValueError("Expected YYYY-MM-DD")
        return v


class IncomingLine(Lot):
    invoice_line_no: Count
    sku: Code
    pack: Code
    factor: Count
    packs: Count
    damaged: Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,18})$")]


class Delivery(Contract):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "receipt_ref": "GR-1",
                    "warehouse": "A",
                    "lines": [
                        {
                            "invoice_line_no": 1,
                            "sku": "00001",
                            "pack": "carton",
                            "factor": 12,
                            "packs": 60,
                            "damaged": "12",
                        }
                    ],
                }
            ]
        }
    )
    receipt_ref: Code
    warehouse: Code
    lines: list[IncomingLine] = Field(min_length=1, max_length=200)


class Close(Contract):
    """Send an empty object. The invoice path determines the closure."""


class Posted(Contract):
    invoice_ref: str
    posted_at: datetime


class ReceivedLine(IncomingLine):
    line_no: int
    units: Quantity
    sellable: Quantity
    held: Quantity


class Closure(Posted):
    """Immutable invoice closure."""


class Receipt(Posted):
    receipt_ref: str
    warehouse: str
    lines: list[ReceivedLine]


class Balance(Contract):
    warehouse: str
    sku: str
    product_name: str
    base_unit: str
    sellable: Quantity
    held: Quantity
    on_site: Quantity


class Movement(Contract):
    kind: Kind
    source_ref: str
    line_no: int
    warehouse: str
    sku: str
    batch: str | None
    expires_on: date | None
    posted_at: datetime
    sellable_delta: Delta
    held_delta: Delta


class Exposure(Contract):
    invoice_ref: str
    supplier: str
    currency: str
    closed: bool
    billed: Quantity
    received: Quantity
    damaged: Quantity
    outstanding: Quantity
    confirmed_shortage: Quantity
    damage_value: Money
    shortage_value: Money
    potential_exposure: Money


class ExposureLine(Exposure):
    line_no: int
    sku: str
    unit_price: Money


class Reconciliation(Exposure):
    lines: list[ExposureLine]


class ReportLine(ExposureLine):
    supplier_currency_exposure: Money = Field(
        description="Full filtered total for this supplier and currency. Repeated on each matching line, never additive."
    )
