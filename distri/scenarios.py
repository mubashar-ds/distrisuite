"""Synthetic acceptance inputs shared by replay and disposable database tests."""

from dataclasses import dataclass
from decimal import Decimal

from . import sample
from .receiving import Event


@dataclass(frozen=True)
class Scenario:
    ref: str
    currency: str
    unit_price: Decimal  # per base unit, including for carton orders
    opening: int
    packs: int
    units_per_pack: int
    events: tuple[Event, ...]

    @property
    def billed(self) -> int:
        return self.packs * self.units_per_pack


INV_104 = Scenario(
    "INV-104",
    sample.CURRENCY,
    sample.UNIT_PRICE,
    sample.OPENING,
    sample.BILLED,
    1,
    tuple(sample.EVENTS),
)

_BOTTLES = 12
INV_PK_001 = Scenario(
    "INV-PK-001",
    "PKR",
    Decimal(500),
    0,
    100,
    _BOTTLES,
    (
        Event("GR-1", "receipt", 60 * _BOTTLES, 12),
        Event("GR-2", "receipt", 38 * _BOTTLES, 4),
        Event("CL-1", "close"),
    ),
)
