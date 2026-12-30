"""Immutable sale and inspection evidence, separate from live eligibility."""

from datetime import datetime
from typing import Annotated

from pydantic import ConfigDict, Field

from distri.api.contracts import Code, Contract, Count, Currency, Price, Quantity
from distri.api.receiving_contracts import Lot, Money


class SaleItem(Lot):
    sku: Code
    pack: Code
    factor: Count
    packs: Count
    unit_price: Price = Field(description="Selling price per base unit")


class Dispatch(Contract):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "sale_ref": "SO-1",
                    "warehouse": "A",
                    "currency": "USD",
                    "lines": [
                        {
                            "sku": "S12",
                            "pack": "each",
                            "factor": 1,
                            "packs": 70,
                            "unit_price": "3.7500",
                        }
                    ],
                }
            ]
        }
    )
    sale_ref: Code
    warehouse: Code
    currency: Currency
    lines: list[SaleItem] = Field(min_length=1, max_length=200)


class SaleSummary(Contract):
    sale_ref: str
    warehouse: str
    currency: str
    posted_at: datetime
    line_count: int


class SoldLine(SaleItem):
    line_no: int
    units: Quantity
    unit_price: Money
    line_value: Money


class Sale(SaleSummary):
    lines: list[SoldLine]
    total: Money


class ReturnableLine(Lot):
    line_no: int
    sku: str
    pack: str
    factor: int
    packs: int
    sold_units: Quantity
    previously_returned_units: Quantity
    remaining_returnable_units: Quantity


class Eligibility(Contract):
    sale_ref: str
    warehouse: str
    lines: list[ReturnableLine]


class Inspection(Contract):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "return_ref": "RT-1",
                    "line_no": 1,
                    "returned_units": "3",
                    "damaged_units": "1",
                }
            ]
        }
    )
    return_ref: Code
    line_no: Count
    returned_units: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]
    damaged_units: Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,18})$")]


class CustomerReturn(Lot):
    return_ref: str
    posted_at: datetime
    sale_ref: str
    warehouse: str
    line_no: int
    sku: str
    returned_units: Quantity
    damaged_units: Quantity
    good_returned_units: Quantity
