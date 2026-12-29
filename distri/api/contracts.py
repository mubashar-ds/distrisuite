"""Explicit public fields for purchasing and receiving. Money travels as decimal text."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Code = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")]
Currency = Literal["USD", "PKR", "EUR", "GBP", "AED", "SAR", "QAR", "OMR", "KWD", "BHD"]
Count = Annotated[int, Field(strict=True, gt=0, le=2147483647)]
Price = Annotated[
    str, Field(pattern=r"^(0|[1-9][0-9]{0,11})(\.[0-9]{1,4})?$", examples=["500.0000"])
]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class Warehouse(Contract):
    warehouse: str
    name: str


class Supplier(Contract):
    supplier: str
    name: str


class Product(Contract):
    sku: str
    product_name: str
    base_unit: str


class Packaging(Contract):
    pack: str
    factor: Count


class Page[T](Contract):
    items: list[T]
    next_cursor: str | None


class PurchaseLine(Contract):
    sku: Code
    pack: Code
    factor: Count
    packs: Count
    unit_price: Price


class Purchase(Contract):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "invoice_ref": "INV-PK-001",
                    "supplier": "S1",
                    "currency": "PKR",
                    "lines": [
                        {
                            "sku": "00001",
                            "pack": "carton",
                            "factor": 12,
                            "packs": 100,
                            "unit_price": "500.0000",
                        }
                    ],
                }
            ]
        }
    )
    invoice_ref: Code
    supplier: Code
    currency: Currency
    lines: list[PurchaseLine] = Field(min_length=1, max_length=200)


Quantity = Annotated[
    str, Field(pattern=r"^(0|[1-9][0-9]*)$", examples=["4611686014132420609"])
]


class ReceivingLine(Contract):
    line_no: int
    sku: str
    pack: str
    factor: int
    packs: int
    units: Quantity


class BilledLine(ReceivingLine):
    unit_price: str


class Summary(Contract):
    invoice_ref: str
    supplier: str
    currency: str
    posted_at: datetime
    line_count: int


class Invoice(Summary):
    lines: list[BilledLine]
    total: str
