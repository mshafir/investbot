"""Duplicate detection against the broker's own order record.

There is no idempotency key, so the broker's order list is the
authoritative answer to "did we already place this?" -- and it survives our
process dying, which is why no local write-ahead journal is needed for
correctness.
"""
import datetime as dt

from .brokers.protocol import OrderRecord

#: Statuses that mean the order will never execute, so it is not a duplicate.
DEAD_STATUSES = frozenset({"CANCELED", "REJECTED", "EXPIRED", "REPLACED"})


def placed_today(orders: list[OrderRecord], today: dt.date) -> set[tuple[str, str]]:
    """Every (symbol, side) with a live order entered today. An undated
    order fails closed: it might be from today."""
    return {
        (o.symbol, o.side) for o in orders or []
        if o.status not in DEAD_STATUSES and (o.entered is None or o.entered == today)
    }


def is_duplicate(symbol: str, side: str, orders: list[OrderRecord], today: dt.date) -> bool:
    """Whether an order for this symbol and side was already placed today."""
    return (symbol, side) in placed_today(orders, today)
