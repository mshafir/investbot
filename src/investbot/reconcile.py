"""Duplicate detection against Schwab's own order record.

There is no idempotency key, so Schwab's order list is the authoritative
answer to "did we already place this?" -- and it survives our process dying,
which is why no local write-ahead journal is needed for correctness.
"""
import datetime as dt

#: Statuses that mean the order will never execute, so it is not a duplicate.
DEAD_STATUSES = frozenset({"CANCELED", "REJECTED", "EXPIRED", "REPLACED"})


def _entered_date(entry: dict) -> dt.date | None:
    raw = entry.get("enteredTime")
    if not raw:
        return None
    try:
        return dt.datetime.strptime(str(raw)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def placed_today(orders, today: dt.date) -> set[tuple[str, str]]:
    """Every (symbol, side) with a live order entered today."""
    found: set[tuple[str, str]] = set()
    for entry in orders or []:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("status", "")).upper() in DEAD_STATUSES:
            continue

        entered = _entered_date(entry)
        # Fail closed: an order we cannot date might be from today.
        if entered is not None and entered != today:
            continue

        for leg in entry.get("orderLegCollection") or []:
            try:
                found.add((leg["instrument"]["symbol"], leg["instruction"]))
            except (KeyError, TypeError):
                continue
    return found


def is_duplicate(symbol: str, side: str, orders, today: dt.date) -> bool:
    """Whether an order for this symbol and side was already placed today."""
    return (symbol, side) in placed_today(orders, today)
