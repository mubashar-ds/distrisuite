"""Fictional case INV-104. All quantities are individual units."""

from decimal import Decimal

from .receiving import Balance, Event, replay

OPENING = 40
BILLED = 120
CURRENCY = "USD"
CURRENCY_SYMBOL = "$"
UNIT_PRICE = Decimal("2.50")
INVOICE_VALUE = BILLED * UNIT_PRICE
EVENTS = [
    Event("GR-1", "receipt", 72, 3),
    Event("GR-2", "receipt", 44, 1),
    Event("CL-1", "close"),
    Event("SO-1", "sale", 70),
    Event("RT-1", "return", 3, 1),
]


def snapshot(step: int) -> Balance:
    return replay(EVENTS[:step], billed=BILLED, opening=OPENING)


if __name__ == "__main__":
    print("INV-104 | opening", snapshot(0))
    for step, event in enumerate(EVENTS, start=1):
        print(event.ref, snapshot(step))
