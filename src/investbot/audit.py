"""Append-only record of every execution decision.

Subsystem 1 was deliberately stateless. This reintroduces persistence for one
narrow reason: when real money moves, the record has to outlive the process.
Records are written before and after each POST, so an interrupted run leaves
evidence of exactly where it stopped.
"""
import datetime as dt
import json
import os
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

from .redact import redact_account

DEFAULT_AUDIT_PATH = Path(
    os.environ.get("INVESTBOT_AUDIT_PATH", "~/.investbot/audit.jsonl")
)

#: Fields whose values are account identifiers, redacted on the way in so an
#: unredacted value cannot reach disk even by mistake.
SENSITIVE_FIELDS = frozenset({"account", "account_hash", "account_number"})

UTC = dt.timezone.utc


def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


class AuditLog:
    """One instance per run. Its run_id ties a run's records together."""

    def __init__(self, path: Path = DEFAULT_AUDIT_PATH, run_id: str | None = None):
        self.path = Path(path).expanduser()
        self.run_id = run_id or new_run_id()

    def record(self, event: str, **fields) -> dict:
        """Append one event. Returns the record as written."""
        payload = {
            "at": dt.datetime.now(UTC).isoformat(),
            "run_id": self.run_id,
            "event": event,
        }
        for key, value in fields.items():
            payload[key] = (
                redact_account(value) if key in SENSITIVE_FIELDS else _jsonable(value)
            )

        self.path.parent.mkdir(parents=True, exist_ok=True)
        existed = self.path.exists()
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload) + "\n")
        if not existed:
            os.chmod(self.path, 0o600)
        return payload

    def read(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [
            json.loads(line)
            for line in self.path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
