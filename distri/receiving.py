"""Replay one invoice line for one SKU, with all quantities in pieces."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Event:
    ref: str
    kind: Literal["receipt", "close", "sale", "return"]
    units: int = 0
    damaged: int = 0


@dataclass(frozen=True)
class Balance:
    sellable: int
    held: int
    received: int
    inbound_damage: int
    pending: int
    short: int
    closed: bool


def replay(events: list[Event], *, billed: int, opening: int) -> Balance:
    """An identical retry has no effect. Changed data needs a new review."""
    if type(billed) is not int or billed <= 0:
        raise ValueError("Billed quantity must be a positive integer")
    if type(opening) is not int or opening < 0:
        raise ValueError("Opening stock must be a non-negative integer")

    seen: dict[str, Event] = {}
    sellable = opening
    held = received = inbound_damage = returnable = 0
    closed = False

    for event in events:
        if (
            not isinstance(event.ref, str)
            or not event.ref
            or event.ref != event.ref.strip()
        ):
            raise ValueError("Use a non-empty, trimmed event ID")
        qty, bad = event.units, event.damaged
        if type(qty) is not int or type(bad) is not int or not 0 <= bad <= qty:
            raise ValueError("Invalid unit or damage count")

        if event.ref in seen:
            if seen[event.ref] != event:
                raise ValueError("Conflicting event ID")
            continue

        if event.kind == "close":
            if closed or qty != 0:
                raise ValueError("Invalid delivery closure")
            closed = True
        elif qty == 0:
            raise ValueError("A movement needs a positive quantity")
        elif event.kind == "receipt":
            if closed or received + qty > billed:
                raise ValueError("Receipt exceeds the open delivery")
            received += qty
            inbound_damage += bad
            sellable += qty - bad
            held += bad
        elif event.kind == "sale":
            if bad or qty > sellable:
                raise ValueError("Sale exceeds usable stock or includes damage")
            sellable -= qty
            returnable += qty
        elif event.kind == "return":
            if qty > returnable:
                raise ValueError("Returns exceed sales")
            returnable -= qty
            sellable += qty - bad
            held += bad
        else:
            raise ValueError("Unknown event type")
        seen[event.ref] = event

    gap = billed - received
    return Balance(
        sellable,
        held,
        received,
        inbound_damage,
        0 if closed else gap,
        gap if closed else 0,
        closed=closed,
    )
