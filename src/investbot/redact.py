"""Redaction applied at every output boundary.

MCP responses land in Claude transcripts, so account identifiers must never
leave this process intact.
"""
from typing import Any

SENSITIVE_KEYS = frozenset({"accountNumber", "accountId", "hashValue"})


def redact_account(value: Any) -> str:
    """Reduce an account identifier to ``****`` plus its last four characters."""
    if value is None:
        return "****"
    text = str(value)
    if len(text) <= 4:
        return "****"
    return "****" + text[-4:]


def redact_payload(obj: Any) -> Any:
    """Recursively copy ``obj``, redacting any value under a sensitive key."""
    if isinstance(obj, dict):
        return {
            key: redact_account(value)
            if key in SENSITIVE_KEYS
            else redact_payload(value)
            for key, value in obj.items()
        }
    if isinstance(obj, list):
        return [redact_payload(item) for item in obj]
    return obj
