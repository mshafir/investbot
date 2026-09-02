"""HTTP outcome classification for connectors that POST orders.

The one place ambiguous status codes are listed, so a second HTTP-based
connector does not re-derive them."""
from typing import Literal

#: Timeouts are the dangerous case: the order may already exist.
AMBIGUOUS_CLIENT_STATUSES = frozenset({408, 425})

Outcome = Literal["placed", "rejected", "ambiguous"]


def classify(status: int) -> Outcome:
    """placed on 2xx success; rejected on a clean 4xx; ambiguous otherwise.

    Ambiguous is the fail-closed default. A code this function has not seen
    is treated as "the order may exist", never as "nothing happened"."""
    if status in (200, 201):
        return "placed"
    if status in AMBIGUOUS_CLIENT_STATUSES or status >= 500:
        return "ambiguous"
    if 400 <= status < 500:
        return "rejected"
    return "ambiguous"
