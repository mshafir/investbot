# investbot: Schwab Connection & Portfolio Inspection — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a read-only Python library and MCP server that lets Claude inspect a Charles Schwab portfolio — positions, balances, quotes, orders, transactions, and derived analytics.

**Architecture:** schwab-py is confined to `auth.py`, which owns the OAuth dance and exposes an authenticated auto-refreshing httpx session plus token-expiry status. Every endpoint call goes through our own thin transport layer into Pydantic models with `Decimal` money. Analytics and the risk gate are pure functions with zero I/O. No persistence, no daemon.

**Tech Stack:** Python 3.12, uv, schwab-py 1.5.1, httpx, Pydantic 2, pydantic-settings, typer, mcp 2.0.0, pytest.

**Spec:** `docs/superpowers/specs/2026-08-21-schwab-portfolio-inspection-design.md`

## Global Constraints

- Python **3.12** exactly (`requires-python = ">=3.12,<3.13"`). schwab-py needs ≥3.10; 3.14 wheel coverage is unverified.
- **Money is always `Decimal`, never `float`.** JSON is parsed with `json.loads(text, parse_float=Decimal)` — never `response.json()`, which produces floats.
- **schwab-py may only be imported in `src/investbot/auth.py`.** Task 13 enforces this with a test.
- **Account numbers and account hashes are redacted to last-4 in every CLI, log, MCP output, and committed fixture.**
- **No order-placement code anywhere in v1.** `risk.py` ships tested but unwired.
- **No test in the default suite makes a network call.** Live tests are marked `contract` and deselected by default.
- Fail closed: unparseable or unexpected responses raise; they never return a guess.

## Verified API facts

These were confirmed by introspecting the installed packages, not from documentation:

| Fact | Value |
|---|---|
| Base URL | `https://api.schwabapi.com` |
| Authenticated session | `schwab.client.Client.session` (authlib OAuth2Client, auto-refreshes access token) |
| Token age | `Client.token_metadata.token_age()` → int seconds; `.creation_timestamp` → unix seconds |
| MCP server class | `from mcp.server import MCPServer` — **`FastMCP` no longer exists in mcp 2.0.0** |
| MCP tool decorator | `@server.tool()`; run via `server.run(transport="stdio")` |

Endpoint paths (all relative to base URL):

```
/trader/v1/accounts/accountNumbers
/trader/v1/accounts                      ?fields=positions
/trader/v1/accounts/{hash}               ?fields=positions
/trader/v1/accounts/{hash}/orders
/trader/v1/accounts/{hash}/transactions
/marketdata/v1/quotes                    ?symbols=A,B,C
```

## Ordering note: fixtures are captured before models are written

Tasks 1–5 need no Schwab credentials. **Task 6 is a human step** where you authorize and capture real (auto-redacted) API payloads to `tests/fixtures/`. Tasks 7+ build models and parsing against those *real* payloads.

This ordering is deliberate. Writing Pydantic models against a guessed response shape and discovering the truth later means rewriting the models, the tests, and the fixtures. Capturing first costs one manual step and removes that whole class of rework.

**Prerequisite for Task 6:** your Schwab app must be approved with both the *Accounts and Trading* and *Market Data* entitlements. If only the former is approved, Task 6 captures everything except quotes, Task 9's quote method is deferred, and the rest of the plan proceeds unchanged.

## File Structure

| File | Responsibility |
|---|---|
| `pyproject.toml` | uv project, deps, pytest config |
| `.env.example` | credential template |
| `risk.toml` | declarative trading limits |
| `src/investbot/config.py` | settings from env |
| `src/investbot/errors.py` | exception hierarchy |
| `src/investbot/redact.py` | account-number redaction |
| `src/investbot/auth.py` | **only** file importing schwab-py; session + token status |
| `src/investbot/transport.py` | HTTP GET, retry/backoff, error mapping, Decimal JSON |
| `src/investbot/models.py` | Pydantic domain models |
| `src/investbot/client.py` | typed endpoint methods returning models |
| `src/investbot/analytics.py` | pure portfolio math |
| `src/investbot/risk.py` | pure risk gate (unwired in v1) |
| `src/investbot/cli.py` | typer CLI |
| `src/investbot/mcp_server.py` | MCP tools |
| `scripts/capture_fixtures.py` | one-shot redacted payload capture |

---

### Task 1: Project scaffolding and configuration

**Files:**
- Create: `pyproject.toml`, `.env.example`, `src/investbot/__init__.py`, `src/investbot/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Consumes: nothing
- Produces: `Settings` (pydantic-settings `BaseSettings`) with fields `schwab_app_key: str`, `schwab_app_secret: str`, `schwab_callback_url: str`, `token_path: Path`, `risk_config_path: Path`; and `load_settings() -> Settings`.

- [ ] **Step 1: Create the project skeleton**

```bash
mkdir -p src/investbot tests scripts
touch src/investbot/__init__.py tests/__init__.py
```

- [ ] **Step 2: Write `pyproject.toml`**

```toml
[project]
name = "investbot"
version = "0.1.0"
description = "Read-only Schwab portfolio inspection for Claude"
requires-python = ">=3.12,<3.13"
dependencies = [
    "schwab-py>=1.5.1",
    "httpx>=0.28.1",
    "pydantic>=2.10",
    "pydantic-settings>=2.7",
    "typer>=0.15",
    "mcp>=2.0.0",
]

[project.scripts]
investbot = "investbot.cli:app"

[dependency-groups]
dev = ["pytest>=8.0", "pytest-cov>=6.0"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/investbot"]

[tool.pytest.ini_options]
pythonpath = ["src"]
testpaths = ["tests"]
markers = ["contract: live read-only calls to Schwab; deselected by default"]
addopts = "-m 'not contract'"
```

The `addopts` line is what guarantees the default suite never hits the network.

- [ ] **Step 3: Write `.env.example`**

```bash
# From your app at https://developer.schwab.com
SCHWAB_APP_KEY=your_app_key_here
SCHWAB_APP_SECRET=your_app_secret_here
# Must match the callback URL registered on your Schwab app exactly.
SCHWAB_CALLBACK_URL=https://127.0.0.1:8182
# Token lives outside the repo on purpose.
TOKEN_PATH=~/.investbot/token.json
RISK_CONFIG_PATH=risk.toml
```

- [ ] **Step 4: Write the failing test**

```python
# tests/test_config.py
from pathlib import Path
import pytest
from investbot.config import Settings, load_settings


def test_settings_read_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("SCHWAB_APP_KEY", "key123")
    monkeypatch.setenv("SCHWAB_APP_SECRET", "secret456")
    monkeypatch.setenv("TOKEN_PATH", str(tmp_path / "token.json"))
    s = load_settings(_env_file=None)
    assert s.schwab_app_key == "key123"
    assert s.schwab_app_secret == "secret456"
    assert s.token_path == tmp_path / "token.json"


def test_callback_url_defaults_to_loopback(monkeypatch):
    monkeypatch.setenv("SCHWAB_APP_KEY", "k")
    monkeypatch.setenv("SCHWAB_APP_SECRET", "s")
    s = load_settings(_env_file=None)
    assert s.schwab_callback_url == "https://127.0.0.1:8182"


def test_token_path_expands_tilde(monkeypatch):
    monkeypatch.setenv("SCHWAB_APP_KEY", "k")
    monkeypatch.setenv("SCHWAB_APP_SECRET", "s")
    monkeypatch.setenv("TOKEN_PATH", "~/somewhere/token.json")
    s = load_settings(_env_file=None)
    assert "~" not in str(s.token_path)
    assert s.token_path.is_absolute()


def test_missing_credentials_raises(monkeypatch):
    monkeypatch.delenv("SCHWAB_APP_KEY", raising=False)
    monkeypatch.delenv("SCHWAB_APP_SECRET", raising=False)
    with pytest.raises(Exception):
        load_settings(_env_file=None)
```

- [ ] **Step 5: Run the test to verify it fails**

Run: `uv run pytest tests/test_config.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.config'`

- [ ] **Step 6: Implement `config.py`**

```python
# src/investbot/config.py
"""Settings loaded from the environment / .env file."""
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Field names map to upper-case env vars."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    schwab_app_key: str
    schwab_app_secret: str
    schwab_callback_url: str = "https://127.0.0.1:8182"
    token_path: Path = Path("~/.investbot/token.json")
    risk_config_path: Path = Path("risk.toml")

    @field_validator("token_path")
    @classmethod
    def _expand(cls, v: Path) -> Path:
        return v.expanduser().resolve()


def load_settings(**overrides) -> Settings:
    """Build Settings, allowing test overrides such as ``_env_file=None``."""
    return Settings(**overrides)
```

- [ ] **Step 7: Run the tests to verify they pass**

Run: `uv run pytest tests/test_config.py -v`
Expected: 4 passed

- [ ] **Step 8: Commit**

```bash
git add pyproject.toml .env.example src tests uv.lock
git commit -m "feat: project scaffolding and settings"
```

---

### Task 2: Errors and redaction primitives

**Files:**
- Create: `src/investbot/errors.py`, `src/investbot/redact.py`
- Test: `tests/test_redact.py`

**Interfaces:**
- Consumes: nothing
- Produces: `InvestbotError`, `AuthError`, `TokenMissingError`, `TokenExpiredError`, `APIError`, `RateLimitError`, `SchwabServerError`, `ParseError`; `redact_account(value: str) -> str`; `redact_payload(obj: Any) -> Any`.

Redaction is security-critical and used at every output boundary, so it gets exhaustive tests before anything depends on it.

- [ ] **Step 1: Write `errors.py`**

```python
# src/investbot/errors.py
"""Exception hierarchy. Everything investbot raises descends from InvestbotError."""


class InvestbotError(Exception):
    """Base class for all investbot errors."""


class AuthError(InvestbotError):
    """Authentication or authorization failure."""


class TokenMissingError(AuthError):
    """No token file exists; the user must run `investbot auth`."""


class TokenExpiredError(AuthError):
    """Refresh token is past its 7-day life; re-authorization required."""


class APIError(InvestbotError):
    """A Schwab API call failed."""


class RateLimitError(APIError):
    """Schwab returned 429 after all retries were exhausted."""


class SchwabServerError(APIError):
    """Schwab returned 5xx after all retries were exhausted."""


class ParseError(InvestbotError):
    """A response could not be parsed into the expected shape."""
```

- [ ] **Step 2: Write the failing test**

```python
# tests/test_redact.py
from investbot.redact import redact_account, redact_payload


def test_redacts_all_but_last_four():
    assert redact_account("123456789") == "****6789"


def test_short_values_fully_redacted():
    assert redact_account("12") == "****"
    assert redact_account("1234") == "****"


def test_empty_and_none_are_safe():
    assert redact_account("") == "****"
    assert redact_account(None) == "****"


def test_redacts_nested_account_keys():
    payload = {
        "securitiesAccount": {
            "accountNumber": "987654321",
            "positions": [{"instrument": {"symbol": "AAPL"}}],
        }
    }
    out = redact_payload(payload)
    assert out["securitiesAccount"]["accountNumber"] == "****4321"
    # non-sensitive data must be preserved exactly
    assert out["securitiesAccount"]["positions"][0]["instrument"]["symbol"] == "AAPL"


def test_redacts_hash_values_and_lists():
    payload = [{"accountNumber": "111122223333", "hashValue": "ABCDEF123456"}]
    out = redact_payload(payload)
    assert out[0]["accountNumber"] == "****3333"
    assert out[0]["hashValue"] == "****3456"


def test_does_not_mutate_input():
    payload = {"accountNumber": "999988887777"}
    redact_payload(payload)
    assert payload["accountNumber"] == "999988887777"


def test_non_string_account_number_is_handled():
    out = redact_payload({"accountNumber": 123456789})
    assert out["accountNumber"] == "****6789"
```

- [ ] **Step 3: Run the test to verify it fails**

Run: `uv run pytest tests/test_redact.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.redact'`

- [ ] **Step 4: Implement `redact.py`**

```python
# src/investbot/redact.py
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
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest tests/test_redact.py -v`
Expected: 7 passed

- [ ] **Step 6: Commit**

```bash
git add src/investbot/errors.py src/investbot/redact.py tests/test_redact.py
git commit -m "feat: error hierarchy and account redaction"
```

---

### Task 3: Auth module — the schwab-py isolation boundary

**Files:**
- Create: `src/investbot/auth.py`
- Test: `tests/test_auth.py`

**Interfaces:**
- Consumes: `Settings` (Task 1), `TokenMissingError` / `TokenExpiredError` (Task 2)
- Produces:
  - `REFRESH_TOKEN_LIFETIME = timedelta(days=7)`, `REAUTH_WARNING_THRESHOLD = timedelta(hours=36)`
  - `TokenStatus` frozen dataclass: `.age: timedelta`, `.expires_at: datetime`, `.remaining: timedelta`, `.is_expired: bool`, `.needs_reauth_soon: bool`
  - `token_status(client, now=None) -> TokenStatus`
  - `load_client(settings) -> Client` — raises `TokenMissingError`
  - `login(settings) -> Client` — runs the browser flow
  - `ensure_fresh(client, now=None) -> TokenStatus` — raises `TokenExpiredError`
  - `session_of(client) -> httpx.Client`

This is the only module permitted to import schwab-py. All datetimes are timezone-aware UTC.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_auth.py
import datetime as dt
from types import SimpleNamespace

import pytest

from investbot.auth import (
    REFRESH_TOKEN_LIFETIME,
    TokenStatus,
    ensure_fresh,
    session_of,
    token_status,
)
from investbot.errors import TokenExpiredError

UTC = dt.timezone.utc


def fake_client(age_seconds: int, session="SESSION"):
    """Mimic the schwab-py Client surface we actually depend on."""
    created = int(dt.datetime(2026, 8, 1, tzinfo=UTC).timestamp())
    return SimpleNamespace(
        session=session,
        token_metadata=SimpleNamespace(
            creation_timestamp=created,
            token_age=lambda: age_seconds,
        ),
    )


def at(created_offset_seconds: int) -> dt.datetime:
    return dt.datetime(2026, 8, 1, tzinfo=UTC) + dt.timedelta(seconds=created_offset_seconds)


def test_status_reports_age_and_expiry():
    client = fake_client(age_seconds=3600)
    status = token_status(client, now=at(3600))
    assert status.age == dt.timedelta(hours=1)
    assert status.expires_at == dt.datetime(2026, 8, 1, tzinfo=UTC) + REFRESH_TOKEN_LIFETIME
    assert status.remaining == REFRESH_TOKEN_LIFETIME - dt.timedelta(hours=1)
    assert not status.is_expired


def test_fresh_token_does_not_need_reauth():
    status = token_status(fake_client(0), now=at(0))
    assert not status.needs_reauth_soon


def test_warns_inside_36_hours_of_expiry():
    # 7 days minus 35 hours
    age = int(REFRESH_TOKEN_LIFETIME.total_seconds()) - 35 * 3600
    status = token_status(fake_client(age), now=at(age))
    assert status.needs_reauth_soon
    assert not status.is_expired


def test_token_past_seven_days_is_expired():
    age = int(REFRESH_TOKEN_LIFETIME.total_seconds()) + 1
    status = token_status(fake_client(age), now=at(age))
    assert status.is_expired
    assert status.remaining <= dt.timedelta(0)


def test_ensure_fresh_raises_on_expired_token():
    age = int(REFRESH_TOKEN_LIFETIME.total_seconds()) + 60
    with pytest.raises(TokenExpiredError):
        ensure_fresh(fake_client(age), now=at(age))


def test_ensure_fresh_returns_status_when_valid():
    status = ensure_fresh(fake_client(120), now=at(120))
    assert isinstance(status, TokenStatus)


def test_session_of_returns_underlying_session():
    assert session_of(fake_client(0, session="S")) == "S"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_auth.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.auth'`

- [ ] **Step 3: Implement `auth.py`**

```python
# src/investbot/auth.py
"""The only module that imports schwab-py.

schwab-py owns the OAuth dance, the local HTTPS callback server, and automatic
access-token refresh. Everything else in investbot sees only an authenticated
httpx session and a TokenStatus.
"""
import datetime as dt
from dataclasses import dataclass

import httpx
from schwab.auth import client_from_login_flow, client_from_token_file

from .config import Settings
from .errors import TokenExpiredError, TokenMissingError

UTC = dt.timezone.utc

#: Schwab refresh tokens expire exactly 7 days after creation and cannot be extended.
REFRESH_TOKEN_LIFETIME = dt.timedelta(days=7)

#: How long before expiry we start telling the user to re-authorize.
REAUTH_WARNING_THRESHOLD = dt.timedelta(hours=36)


@dataclass(frozen=True)
class TokenStatus:
    """Where the refresh token sits in its 7-day life."""

    age: dt.timedelta
    expires_at: dt.datetime
    remaining: dt.timedelta

    @property
    def is_expired(self) -> bool:
        return self.remaining <= dt.timedelta(0)

    @property
    def needs_reauth_soon(self) -> bool:
        return self.remaining <= REAUTH_WARNING_THRESHOLD

    def describe(self) -> str:
        if self.is_expired:
            return "EXPIRED - run `investbot auth`"
        hours = int(self.remaining.total_seconds() // 3600)
        urgency = " - re-authorize soon" if self.needs_reauth_soon else ""
        return f"valid, {hours}h remaining{urgency}"


def token_status(client, now: dt.datetime | None = None) -> TokenStatus:
    """Compute token lifetime from schwab-py's recorded creation timestamp."""
    now = now or dt.datetime.now(UTC)
    created = dt.datetime.fromtimestamp(
        client.token_metadata.creation_timestamp, tz=UTC
    )
    expires_at = created + REFRESH_TOKEN_LIFETIME
    return TokenStatus(
        age=now - created, expires_at=expires_at, remaining=expires_at - now
    )


def ensure_fresh(client, now: dt.datetime | None = None) -> TokenStatus:
    """Abort before any action if the token is dead.

    Called at the top of every operation so an expired token can never
    produce a partially executed run.
    """
    status = token_status(client, now=now)
    if status.is_expired:
        raise TokenExpiredError(
            f"Refresh token expired at {status.expires_at.isoformat()}. "
            "Run `investbot auth` to re-authorize."
        )
    return status


def load_client(settings: Settings):
    """Load a client from the stored token. Does not open a browser."""
    if not settings.token_path.exists():
        raise TokenMissingError(
            f"No token at {settings.token_path}. Run `investbot auth` first."
        )
    return client_from_token_file(
        token_path=str(settings.token_path),
        api_key=settings.schwab_app_key,
        app_secret=settings.schwab_app_secret,
    )


def login(settings: Settings):
    """Run the interactive browser login flow and persist a fresh token."""
    settings.token_path.parent.mkdir(parents=True, exist_ok=True)
    client = client_from_login_flow(
        api_key=settings.schwab_app_key,
        app_secret=settings.schwab_app_secret,
        callback_url=settings.schwab_callback_url,
        token_path=str(settings.token_path),
    )
    settings.token_path.chmod(0o600)
    return client


def session_of(client) -> httpx.Client:
    """The authenticated, auto-refreshing httpx session behind the client."""
    return client.session
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_auth.py -v`
Expected: 7 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/auth.py tests/test_auth.py
git commit -m "feat: auth boundary with token expiry tracking"
```

---

### Task 4: Transport layer — retries, error mapping, Decimal JSON

**Files:**
- Create: `src/investbot/transport.py`
- Test: `tests/test_transport.py`

**Interfaces:**
- Consumes: errors from Task 2
- Produces: `BASE_URL: str`, `get_json(session, path, params=None, *, max_attempts=4, sleep=time.sleep) -> Any`

Two things make this its own task. **Retries apply only to GETs** — nothing that could later become a write is ever blind-retried. And **JSON is parsed with `parse_float=Decimal`**, which is the single point where float contamination of money is prevented; parsing anywhere else would silently reintroduce it.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_transport.py
from decimal import Decimal

import pytest

from investbot.errors import (
    AuthError,
    APIError,
    ParseError,
    RateLimitError,
    SchwabServerError,
)
from investbot.transport import BASE_URL, get_json


class FakeResponse:
    def __init__(self, status_code, text="", headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}


class FakeSession:
    """Records calls and replays a scripted list of responses."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def get(self, url, params=None):
        self.calls.append((url, params))
        return self._responses.pop(0)


def test_returns_parsed_json():
    session = FakeSession([FakeResponse(200, '{"a": 1}')])
    assert get_json(session, "/trader/v1/accounts") == {"a": 1}


def test_builds_full_url_and_passes_params():
    session = FakeSession([FakeResponse(200, "{}")])
    get_json(session, "/marketdata/v1/quotes", {"symbols": "AAPL"})
    assert session.calls[0][0] == BASE_URL + "/marketdata/v1/quotes"
    assert session.calls[0][1] == {"symbols": "AAPL"}


def test_money_parses_as_decimal_not_float():
    session = FakeSession([FakeResponse(200, '{"marketValue": 1234.56}')])
    value = get_json(session, "/x")["marketValue"]
    assert isinstance(value, Decimal)
    assert value == Decimal("1234.56")


def test_retries_on_500_then_succeeds():
    session = FakeSession([FakeResponse(500), FakeResponse(200, '{"ok": true}')])
    slept = []
    assert get_json(session, "/x", sleep=slept.append) == {"ok": True}
    assert len(slept) == 1


def test_retries_on_429_then_succeeds():
    session = FakeSession([FakeResponse(429), FakeResponse(200, "{}")])
    assert get_json(session, "/x", sleep=lambda _: None) == {}


def test_backoff_is_exponential():
    session = FakeSession([FakeResponse(500), FakeResponse(500), FakeResponse(200, "{}")])
    slept = []
    get_json(session, "/x", sleep=slept.append)
    assert slept[1] > slept[0]


def test_honors_retry_after_header():
    session = FakeSession([FakeResponse(429, headers={"Retry-After": "7"}), FakeResponse(200, "{}")])
    slept = []
    get_json(session, "/x", sleep=slept.append)
    assert slept[0] == 7.0


def test_raises_rate_limit_after_exhausting_retries():
    session = FakeSession([FakeResponse(429)] * 4)
    with pytest.raises(RateLimitError):
        get_json(session, "/x", max_attempts=4, sleep=lambda _: None)


def test_raises_server_error_after_exhausting_retries():
    session = FakeSession([FakeResponse(503)] * 4)
    with pytest.raises(SchwabServerError):
        get_json(session, "/x", max_attempts=4, sleep=lambda _: None)


def test_401_raises_auth_error_without_retrying():
    session = FakeSession([FakeResponse(401)])
    with pytest.raises(AuthError):
        get_json(session, "/x", sleep=lambda _: None)
    assert len(session.calls) == 1


def test_404_raises_api_error_without_retrying():
    session = FakeSession([FakeResponse(404)])
    with pytest.raises(APIError):
        get_json(session, "/x", sleep=lambda _: None)
    assert len(session.calls) == 1


def test_unparseable_body_fails_closed():
    session = FakeSession([FakeResponse(200, "not json at all")])
    with pytest.raises(ParseError):
        get_json(session, "/x")
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_transport.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.transport'`

- [ ] **Step 3: Implement `transport.py`**

```python
# src/investbot/transport.py
"""HTTP layer for Schwab REST calls.

Only idempotent GETs live here, so retrying is always safe. When order
placement is added later it must NOT reuse this retry path.
"""
import json
import time
from decimal import Decimal
from typing import Any, Callable

from .errors import (
    APIError,
    AuthError,
    ParseError,
    RateLimitError,
    SchwabServerError,
)

BASE_URL = "https://api.schwabapi.com"

RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})

_BASE_BACKOFF_SECONDS = 0.5


def _backoff_seconds(attempt: int, response) -> float:
    """Exponential backoff, unless Schwab told us exactly how long to wait."""
    retry_after = response.headers.get("Retry-After")
    if retry_after:
        try:
            return float(retry_after)
        except ValueError:
            pass
    return _BASE_BACKOFF_SECONDS * (2 ** (attempt - 1))


def get_json(
    session,
    path: str,
    params: dict | None = None,
    *,
    max_attempts: int = 4,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """GET ``path`` and return parsed JSON with money as ``Decimal``.

    Raises AuthError, RateLimitError, SchwabServerError, APIError, or ParseError.
    Never returns a partial or guessed result.
    """
    url = BASE_URL + path
    response = None

    for attempt in range(1, max_attempts + 1):
        response = session.get(url, params=params or {})
        status = response.status_code

        if status == 200:
            try:
                # parse_float=Decimal is the ONLY thing keeping floats out of money.
                return json.loads(response.text, parse_float=Decimal)
            except (ValueError, TypeError) as exc:
                raise ParseError(
                    f"Could not parse response from {path}: {exc}"
                ) from exc

        if status in (401, 403):
            raise AuthError(
                f"Schwab rejected the request to {path} with {status}. "
                "The token may be expired or the app may lack this entitlement."
            )

        if status in RETRYABLE_STATUSES and attempt < max_attempts:
            sleep(_backoff_seconds(attempt, response))
            continue

        break

    status = response.status_code
    if status == 429:
        raise RateLimitError(f"Rate limited by Schwab on {path} after {max_attempts} attempts.")
    if status >= 500:
        raise SchwabServerError(f"Schwab server error {status} on {path} after {max_attempts} attempts.")
    raise APIError(f"Unexpected status {status} from {path}.")
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_transport.py -v`
Expected: 12 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/transport.py tests/test_transport.py
git commit -m "feat: HTTP transport with retries and Decimal money parsing"
```

---

### Task 5: CLI auth commands and the fixture capture script

**Files:**
- Create: `src/investbot/cli.py`, `scripts/capture_fixtures.py`
- Test: `tests/test_cli_auth.py`

**Interfaces:**
- Consumes: `load_settings`, `login`, `load_client`, `token_status`, `redact_payload`, `get_json`
- Produces: typer `app` with commands `auth` and `token`; `scripts/capture_fixtures.py` writing redacted JSON into `tests/fixtures/`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_cli_auth.py
import datetime as dt
from types import SimpleNamespace

from typer.testing import CliRunner

from investbot import cli
from investbot.auth import REFRESH_TOKEN_LIFETIME, TokenStatus

runner = CliRunner()


def _status(remaining: dt.timedelta) -> TokenStatus:
    now = dt.datetime(2026, 8, 1, tzinfo=dt.timezone.utc)
    return TokenStatus(
        age=REFRESH_TOKEN_LIFETIME - remaining,
        expires_at=now + remaining,
        remaining=remaining,
    )


def test_token_command_reports_valid_token(monkeypatch):
    monkeypatch.setattr(cli, "load_settings", lambda: SimpleNamespace(token_path="/x"))
    monkeypatch.setattr(cli, "load_client", lambda s: "CLIENT")
    monkeypatch.setattr(cli, "token_status", lambda c: _status(dt.timedelta(days=5)))
    result = runner.invoke(cli.app, ["token"])
    assert result.exit_code == 0
    assert "valid" in result.stdout


def test_token_command_exits_nonzero_when_expired(monkeypatch):
    monkeypatch.setattr(cli, "load_settings", lambda: SimpleNamespace(token_path="/x"))
    monkeypatch.setattr(cli, "load_client", lambda s: "CLIENT")
    monkeypatch.setattr(cli, "token_status", lambda c: _status(dt.timedelta(seconds=-1)))
    result = runner.invoke(cli.app, ["token"])
    assert result.exit_code == 1
    assert "EXPIRED" in result.stdout


def test_token_command_warns_near_expiry(monkeypatch):
    monkeypatch.setattr(cli, "load_settings", lambda: SimpleNamespace(token_path="/x"))
    monkeypatch.setattr(cli, "load_client", lambda s: "CLIENT")
    monkeypatch.setattr(cli, "token_status", lambda c: _status(dt.timedelta(hours=10)))
    result = runner.invoke(cli.app, ["token"])
    assert result.exit_code == 0
    assert "re-authorize soon" in result.stdout
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_cli_auth.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.cli'`

- [ ] **Step 3: Implement the auth half of `cli.py`**

```python
# src/investbot/cli.py
"""Command line interface."""
import typer

from .auth import load_client, login, token_status
from .config import load_settings
from .errors import InvestbotError

app = typer.Typer(help="Inspect a Charles Schwab portfolio.", no_args_is_help=True)


@app.command()
def auth() -> None:
    """Authorize with Schwab in a browser. Resets the 7-day token clock."""
    settings = load_settings()
    try:
        client = login(settings)
    except InvestbotError as exc:
        typer.echo(f"Authorization failed: {exc}")
        raise typer.Exit(1)
    status = token_status(client)
    typer.echo(f"Authorized. Token expires {status.expires_at.isoformat()}.")


@app.command()
def token() -> None:
    """Report how much life the refresh token has left."""
    settings = load_settings()
    try:
        client = load_client(settings)
    except InvestbotError as exc:
        typer.echo(str(exc))
        raise typer.Exit(1)

    status = token_status(client)
    typer.echo(f"Token: {status.describe()}")
    typer.echo(f"Expires: {status.expires_at.isoformat()}")
    if status.is_expired:
        raise typer.Exit(1)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_cli_auth.py -v`
Expected: 3 passed

- [ ] **Step 5: Write the fixture capture script**

```python
# scripts/capture_fixtures.py
"""Capture real Schwab payloads as redacted test fixtures.

Run once, after `investbot auth`, to ground the models in real data:

    uv run python scripts/capture_fixtures.py

Every payload is redacted before it touches disk. Review the files before
committing them.
"""
import json
import sys
from pathlib import Path

from investbot.auth import ensure_fresh, load_client, session_of
from investbot.config import load_settings
from investbot.errors import InvestbotError
from investbot.redact import redact_payload
from investbot.transport import get_json

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def save(name: str, payload) -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    path = FIXTURES / f"{name}.json"
    path.write_text(json.dumps(redact_payload(payload), indent=2, default=str))
    print(f"  wrote {path.relative_to(Path.cwd())}")


def main() -> int:
    settings = load_settings()
    client = load_client(settings)
    ensure_fresh(client)
    session = session_of(client)

    print("Capturing account numbers...")
    account_numbers = get_json(session, "/trader/v1/accounts/accountNumbers")
    save("account_numbers", account_numbers)

    print("Capturing accounts with positions...")
    accounts = get_json(session, "/trader/v1/accounts", {"fields": "positions"})
    save("accounts_with_positions", accounts)

    # The un-redacted hash is needed for per-account calls but is never saved.
    account_hash = account_numbers[0]["hashValue"]

    print("Capturing orders...")
    save("orders", get_json(session, f"/trader/v1/accounts/{account_hash}/orders"))

    print("Capturing transactions...")
    save(
        "transactions",
        get_json(
            session,
            f"/trader/v1/accounts/{account_hash}/transactions",
            {"types": "TRADE"},
        ),
    )

    symbols = sorted(
        {
            p["instrument"]["symbol"]
            for acct in accounts
            for p in acct["securitiesAccount"].get("positions", [])
        }
    )
    if symbols:
        print(f"Capturing quotes for {len(symbols)} symbols...")
        try:
            save("quotes", get_json(session, "/marketdata/v1/quotes",
                                    {"symbols": ",".join(symbols)}))
        except InvestbotError as exc:
            # Market Data is a separately approved entitlement.
            print(f"  SKIPPED quotes: {exc}")

    print("Done. Review the fixtures for leaked identifiers before committing.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 6: Commit**

```bash
git add src/investbot/cli.py scripts/capture_fixtures.py tests/test_cli_auth.py
git commit -m "feat: auth CLI commands and fixture capture script"
```

---

### Task 6: HUMAN STEP — authorize and capture fixtures

**No code is written in this task.** It produces the real data that Tasks 7–9 are built against.

- [ ] **Step 1: Register the callback URL**

On your app at developer.schwab.com, confirm the callback URL is exactly `https://127.0.0.1:8182`. It must match `SCHWAB_CALLBACK_URL` character for character.

- [ ] **Step 2: Create `.env`**

```bash
cp .env.example .env
# edit .env with your real app key and secret
```

- [ ] **Step 3: Authorize**

```bash
uv run investbot auth
```

A browser opens; log in and approve. Your browser will warn about a self-signed certificate for `127.0.0.1` — that is expected, since schwab-py runs a local HTTPS server to catch the callback. Expected output: `Authorized. Token expires <date>.`

- [ ] **Step 4: Verify token status**

```bash
uv run investbot token
```

Expected: `Token: valid, ~167h remaining`

- [ ] **Step 5: Capture fixtures**

```bash
uv run python scripts/capture_fixtures.py
```

Expected: files written to `tests/fixtures/`. If quotes are skipped with a 401/403, your app lacks the Market Data entitlement — note this, and skip the quote portions of Tasks 7 and 9.

- [ ] **Step 6: Manually review every fixture for leaked identifiers**

```bash
grep -rE '[0-9]{6,}' tests/fixtures/ || echo "no long digit runs found"
```

Read each file. Confirm no full account numbers or hashes survived. **Do not commit until this passes** — these files go into git permanently.

- [ ] **Step 7: Commit the fixtures**

```bash
git add tests/fixtures/
git commit -m "test: add redacted Schwab API fixtures captured from live account"
```

---

### Task 7: Domain models

**Files:**
- Create: `src/investbot/models.py`
- Test: `tests/test_models.py`

**Interfaces:**
- Consumes: fixtures from Task 6, `ParseError` from Task 2
- Produces: `Instrument`, `Position`, `Balances`, `Account`, `Quote`, `AccountRef`; and `parse_accounts(payload) -> list[Account]`, `parse_account_numbers(payload) -> list[AccountRef]`, `parse_quotes(payload) -> list[Quote]`.

**Before writing code:** open `tests/fixtures/accounts_with_positions.json` and compare its field names against the model below. **Where they differ, the fixture is correct and the model must change.** The field names here reflect Schwab's documented shape but were not observed live.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_models.py
import json
from decimal import Decimal
from pathlib import Path

import pytest

from investbot.errors import ParseError
from investbot.models import Account, parse_account_numbers, parse_accounts

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(), parse_float=Decimal)


def test_parses_real_accounts_fixture():
    accounts = parse_accounts(load_fixture("accounts_with_positions"))
    assert accounts
    assert all(isinstance(a, Account) for a in accounts)


def test_all_money_fields_are_decimal():
    for account in parse_accounts(load_fixture("accounts_with_positions")):
        assert isinstance(account.balances.liquidation_value, Decimal)
        for position in account.positions:
            assert isinstance(position.market_value, Decimal)
            assert isinstance(position.average_price, Decimal)


def test_position_quantity_is_signed_net():
    """Long minus short, so a short position reads negative."""
    from investbot.models import Instrument, Position

    short = Position(
        instrument=Instrument(symbol="X", asset_type="EQUITY"),
        long_quantity=Decimal("0"),
        short_quantity=Decimal("5"),
        average_price=Decimal("10"),
        market_value=Decimal("-50"),
        current_day_profit_loss=Decimal("0"),
        long_open_profit_loss=Decimal("0"),
    )
    assert short.quantity == Decimal("-5")


def test_parses_account_numbers_fixture():
    refs = parse_account_numbers(load_fixture("account_numbers"))
    assert refs
    assert all(r.hash_value for r in refs)


def test_malformed_payload_fails_closed():
    with pytest.raises(ParseError):
        parse_accounts([{"unexpected": "shape"}])


def test_account_with_no_positions_parses_to_empty_list():
    payload = load_fixture("accounts_with_positions")
    stripped = json.loads(json.dumps(payload, default=str))
    for entry in stripped:
        entry["securitiesAccount"].pop("positions", None)
    assert parse_accounts(stripped)[0].positions == []
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_models.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.models'`

- [ ] **Step 3: Implement `models.py`**

```python
# src/investbot/models.py
"""Domain models. Money is Decimal everywhere."""
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from .errors import ParseError
from .redact import redact_account


class Instrument(BaseModel):
    symbol: str
    asset_type: str = Field(alias="assetType")
    cusip: str | None = None
    description: str | None = None

    model_config = {"populate_by_name": True}


class Position(BaseModel):
    instrument: Instrument
    long_quantity: Decimal = Field(Decimal("0"), alias="longQuantity")
    short_quantity: Decimal = Field(Decimal("0"), alias="shortQuantity")
    average_price: Decimal = Field(Decimal("0"), alias="averagePrice")
    market_value: Decimal = Field(Decimal("0"), alias="marketValue")
    current_day_profit_loss: Decimal = Field(
        Decimal("0"), alias="currentDayProfitLoss"
    )
    long_open_profit_loss: Decimal = Field(Decimal("0"), alias="longOpenProfitLoss")

    model_config = {"populate_by_name": True}

    @property
    def symbol(self) -> str:
        return self.instrument.symbol

    @property
    def quantity(self) -> Decimal:
        """Net signed quantity: negative when net short."""
        return self.long_quantity - self.short_quantity

    @property
    def cost_basis(self) -> Decimal:
        return self.average_price * self.quantity

    @property
    def unrealized_pl(self) -> Decimal:
        return self.market_value - self.cost_basis


class Balances(BaseModel):
    cash_balance: Decimal = Field(Decimal("0"), alias="cashBalance")
    liquidation_value: Decimal = Field(Decimal("0"), alias="liquidationValue")
    buying_power: Decimal = Field(Decimal("0"), alias="buyingPower")
    equity: Decimal = Field(Decimal("0"), alias="equity")

    model_config = {"populate_by_name": True}


class Account(BaseModel):
    account_number: str
    account_type: str
    balances: Balances
    positions: list[Position] = []

    @property
    def display_number(self) -> str:
        return redact_account(self.account_number)


class AccountRef(BaseModel):
    account_number: str = Field(alias="accountNumber")
    hash_value: str = Field(alias="hashValue")

    model_config = {"populate_by_name": True}


class Quote(BaseModel):
    symbol: str
    last_price: Decimal = Decimal("0")
    bid_price: Decimal = Decimal("0")
    ask_price: Decimal = Decimal("0")
    net_change: Decimal = Decimal("0")
    net_percent_change: Decimal = Decimal("0")
    total_volume: int = 0


def parse_accounts(payload: Any) -> list[Account]:
    """Parse the /trader/v1/accounts response."""
    try:
        accounts = []
        for entry in payload:
            securities = entry["securitiesAccount"]
            accounts.append(
                Account(
                    account_number=str(securities["accountNumber"]),
                    account_type=securities.get("type", "UNKNOWN"),
                    balances=Balances(**securities.get("currentBalances", {})),
                    positions=[
                        Position(**p) for p in securities.get("positions", [])
                    ],
                )
            )
        return accounts
    except (KeyError, TypeError, ValidationError) as exc:
        raise ParseError(f"Unexpected accounts payload: {exc}") from exc


def parse_account_numbers(payload: Any) -> list[AccountRef]:
    """Parse the /trader/v1/accounts/accountNumbers response."""
    try:
        return [AccountRef(**entry) for entry in payload]
    except (KeyError, TypeError, ValidationError) as exc:
        raise ParseError(f"Unexpected accountNumbers payload: {exc}") from exc


def parse_quotes(payload: Any) -> list[Quote]:
    """Parse the /marketdata/v1/quotes response (a symbol-keyed mapping)."""
    try:
        quotes = []
        for symbol, entry in payload.items():
            detail = entry.get("quote", {})
            quotes.append(
                Quote(
                    symbol=symbol,
                    last_price=detail.get("lastPrice", Decimal("0")),
                    bid_price=detail.get("bidPrice", Decimal("0")),
                    ask_price=detail.get("askPrice", Decimal("0")),
                    net_change=detail.get("netChange", Decimal("0")),
                    net_percent_change=detail.get("netPercentChange", Decimal("0")),
                    total_volume=detail.get("totalVolume", 0),
                )
            )
        return quotes
    except (AttributeError, TypeError, ValidationError) as exc:
        raise ParseError(f"Unexpected quotes payload: {exc}") from exc
```

- [ ] **Step 4: Reconcile against the real fixture**

Run: `uv run pytest tests/test_models.py -v`

If parsing fails, the fixture is authoritative — correct the aliases in `models.py` to match the captured field names. Repeat until green.

- [ ] **Step 5: Commit**

```bash
git add src/investbot/models.py tests/test_models.py
git commit -m "feat: domain models parsed from live-captured fixtures"
```

---

### Task 8: Analytics

**Files:**
- Create: `src/investbot/analytics.py`
- Test: `tests/test_analytics.py`

**Interfaces:**
- Consumes: `Position`, `Balances`, `Account` (Task 7)
- Produces: `total_market_value(positions) -> Decimal`, `allocation_by_symbol(positions) -> dict[str, Decimal]`, `allocation_by_asset_type(positions) -> dict[str, Decimal]`, `concentration(positions, top_n=5) -> Decimal`, `largest_movers(positions, limit=5) -> list[Position]`, `cash_drag(account) -> Decimal`.

Pure functions, no I/O. Allocations are fractions in `[0, 1]`. Per the spec, allocation is by symbol and asset type only — Schwab does not return sector.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_analytics.py
from decimal import Decimal

from investbot.analytics import (
    allocation_by_asset_type,
    allocation_by_symbol,
    cash_drag,
    concentration,
    largest_movers,
    total_market_value,
)
from investbot.models import Account, Balances, Instrument, Position


def pos(symbol, value, asset_type="EQUITY", day_pl="0", qty="1"):
    return Position(
        instrument=Instrument(symbol=symbol, asset_type=asset_type),
        long_quantity=Decimal(qty),
        short_quantity=Decimal("0"),
        average_price=Decimal("1"),
        market_value=Decimal(value),
        current_day_profit_loss=Decimal(day_pl),
        long_open_profit_loss=Decimal("0"),
    )


def test_total_market_value_sums_positions():
    assert total_market_value([pos("A", "100"), pos("B", "50")]) == Decimal("150")


def test_total_market_value_of_empty_is_zero():
    assert total_market_value([]) == Decimal("0")


def test_allocation_by_symbol_returns_fractions():
    alloc = allocation_by_symbol([pos("A", "75"), pos("B", "25")])
    assert alloc["A"] == Decimal("0.75")
    assert alloc["B"] == Decimal("0.25")


def test_allocation_sums_duplicate_symbols():
    alloc = allocation_by_symbol([pos("A", "50"), pos("A", "50")])
    assert alloc["A"] == Decimal("1")


def test_allocation_of_empty_is_empty_dict():
    assert allocation_by_symbol([]) == {}


def test_allocation_with_zero_total_does_not_divide_by_zero():
    assert allocation_by_symbol([pos("A", "0")]) == {"A": Decimal("0")}


def test_allocation_by_asset_type_groups_correctly():
    alloc = allocation_by_asset_type(
        [pos("A", "50"), pos("B", "25", asset_type="OPTION"), pos("C", "25")]
    )
    assert alloc["EQUITY"] == Decimal("0.75")
    assert alloc["OPTION"] == Decimal("0.25")


def test_concentration_is_share_held_by_top_n():
    positions = [pos("A", "50"), pos("B", "30"), pos("C", "20")]
    assert concentration(positions, top_n=2) == Decimal("0.8")


def test_concentration_of_empty_is_zero():
    assert concentration([]) == Decimal("0")


def test_concentration_top_n_larger_than_portfolio_is_one():
    assert concentration([pos("A", "10")], top_n=5) == Decimal("1")


def test_largest_movers_sorted_by_absolute_day_pl():
    positions = [pos("A", "10", day_pl="-90"), pos("B", "10", day_pl="40")]
    movers = largest_movers(positions, limit=2)
    assert [m.symbol for m in movers] == ["A", "B"]


def test_cash_drag_is_cash_over_liquidation_value():
    account = Account(
        account_number="123456789",
        account_type="MARGIN",
        balances=Balances(cash_balance=Decimal("25"), liquidation_value=Decimal("100")),
        positions=[],
    )
    assert cash_drag(account) == Decimal("0.25")


def test_cash_drag_with_zero_liquidation_value_is_zero():
    account = Account(
        account_number="1",
        account_type="CASH",
        balances=Balances(cash_balance=Decimal("0"), liquidation_value=Decimal("0")),
        positions=[],
    )
    assert cash_drag(account) == Decimal("0")


def test_negative_cash_balance_yields_negative_drag():
    account = Account(
        account_number="1",
        account_type="MARGIN",
        balances=Balances(cash_balance=Decimal("-50"), liquidation_value=Decimal("100")),
        positions=[],
    )
    assert cash_drag(account) == Decimal("-0.5")
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_analytics.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.analytics'`

- [ ] **Step 3: Implement `analytics.py`**

```python
# src/investbot/analytics.py
"""Pure portfolio math. No I/O, no network, no state.

Allocation is by symbol and asset type only. Schwab positions carry
assetType but not sector, so sector allocation is out of scope for v1.
"""
from collections import defaultdict
from decimal import Decimal

from .models import Account, Position

ZERO = Decimal("0")


def total_market_value(positions: list[Position]) -> Decimal:
    return sum((p.market_value for p in positions), ZERO)


def _fractions(totals: dict[str, Decimal]) -> dict[str, Decimal]:
    grand_total = sum(totals.values(), ZERO)
    if grand_total == ZERO:
        return {key: ZERO for key in totals}
    return {key: value / grand_total for key, value in totals.items()}


def allocation_by_symbol(positions: list[Position]) -> dict[str, Decimal]:
    """Fraction of total market value held in each symbol."""
    totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for position in positions:
        totals[position.symbol] += position.market_value
    return _fractions(dict(totals))


def allocation_by_asset_type(positions: list[Position]) -> dict[str, Decimal]:
    """Fraction of total market value held in each Schwab asset type."""
    totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for position in positions:
        totals[position.instrument.asset_type] += position.market_value
    return _fractions(dict(totals))


def concentration(positions: list[Position], top_n: int = 5) -> Decimal:
    """Share of the portfolio held in its ``top_n`` largest positions."""
    total = total_market_value(positions)
    if total == ZERO:
        return ZERO
    largest = sorted((p.market_value for p in positions), reverse=True)[:top_n]
    return sum(largest, ZERO) / total


def largest_movers(positions: list[Position], limit: int = 5) -> list[Position]:
    """Positions with the biggest absolute move today, largest first."""
    return sorted(
        positions, key=lambda p: abs(p.current_day_profit_loss), reverse=True
    )[:limit]


def cash_drag(account: Account) -> Decimal:
    """Fraction of account value sitting in cash."""
    liquidation_value = account.balances.liquidation_value
    if liquidation_value == ZERO:
        return ZERO
    return account.balances.cash_balance / liquidation_value
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_analytics.py -v`
Expected: 14 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/analytics.py tests/test_analytics.py
git commit -m "feat: portfolio analytics"
```

---

### Task 9: Typed client

**Files:**
- Create: `src/investbot/client.py`
- Test: `tests/test_client.py`

**Interfaces:**
- Consumes: `auth` (Task 3), `transport.get_json` (Task 4), `models` (Task 7)
- Produces: `InvestbotClient` with `from_settings(settings) -> InvestbotClient`, `.token_status() -> TokenStatus`, `.get_account_refs() -> list[AccountRef]`, `.get_accounts() -> list[Account]`, `.get_quotes(symbols) -> list[Quote]`, `.get_orders(account_hash, **kw) -> list[dict]`, `.get_transactions(account_hash, **kw) -> list[dict]`.

Orders and transactions are returned as redacted dicts in v1 — nothing consumes them structurally yet, and modeling them without a consumer would be speculative. Positions, balances, and quotes are fully modeled because analytics depends on them.

**Every public method calls `ensure_fresh` first**, so an expired token aborts before any work begins.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_client.py
import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import pytest

from investbot.client import InvestbotClient
from investbot.errors import TokenExpiredError

FIXTURES = Path(__file__).parent / "fixtures"
UTC = dt.timezone.utc


def load_fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(), parse_float=Decimal)


class FakeTokenMetadata:
    def __init__(self, created):
        self.creation_timestamp = int(created.timestamp())

    def token_age(self):
        return 0


class FakeSchwabClient:
    def __init__(self, created):
        self.session = "SESSION"
        self.token_metadata = FakeTokenMetadata(created)


def make_client(monkeypatch, routes, age_days=1):
    created = dt.datetime.now(UTC) - dt.timedelta(days=age_days)
    schwab_client = FakeSchwabClient(created)

    def fake_get_json(session, path, params=None, **kwargs):
        assert session == "SESSION"
        return routes[path]

    monkeypatch.setattr("investbot.client.get_json", fake_get_json)
    return InvestbotClient(schwab_client)


def test_get_accounts_returns_models(monkeypatch):
    client = make_client(
        monkeypatch,
        {"/trader/v1/accounts": load_fixture("accounts_with_positions")},
    )
    accounts = client.get_accounts()
    assert accounts
    assert isinstance(accounts[0].balances.liquidation_value, Decimal)


def test_get_account_refs_returns_models(monkeypatch):
    client = make_client(
        monkeypatch,
        {"/trader/v1/accounts/accountNumbers": load_fixture("account_numbers")},
    )
    assert client.get_account_refs()


def test_expired_token_aborts_before_any_request(monkeypatch):
    calls = []

    def fake_get_json(session, path, params=None, **kwargs):
        calls.append(path)
        return []

    monkeypatch.setattr("investbot.client.get_json", fake_get_json)
    created = dt.datetime.now(UTC) - dt.timedelta(days=8)
    client = InvestbotClient(FakeSchwabClient(created))

    with pytest.raises(TokenExpiredError):
        client.get_accounts()
    assert calls == []


def test_get_quotes_with_empty_symbol_list_skips_the_call(monkeypatch):
    calls = []

    def fake_get_json(session, path, params=None, **kwargs):
        calls.append(path)
        return {}

    monkeypatch.setattr("investbot.client.get_json", fake_get_json)
    created = dt.datetime.now(UTC) - dt.timedelta(days=1)
    client = InvestbotClient(FakeSchwabClient(created))

    assert client.get_quotes([]) == []
    assert calls == []


def test_orders_are_redacted(monkeypatch):
    client = make_client(
        monkeypatch,
        {"/trader/v1/accounts/HASH/orders": [{"accountNumber": "123456789"}]},
    )
    orders = client.get_orders("HASH")
    assert orders[0]["accountNumber"] == "****6789"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_client.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.client'`

- [ ] **Step 3: Implement `client.py`**

```python
# src/investbot/client.py
"""Typed, read-only access to the Schwab Trader and Market Data APIs.

Every method verifies token freshness before issuing a request, so an
expired token can never produce a partially completed operation.
"""
from .auth import TokenStatus, ensure_fresh, load_client, session_of, token_status
from .config import Settings
from .models import (
    Account,
    AccountRef,
    Quote,
    parse_account_numbers,
    parse_accounts,
    parse_quotes,
)
from .redact import redact_payload
from .transport import get_json


class InvestbotClient:
    """Read-only Schwab client. Contains no order-placement code by design."""

    def __init__(self, schwab_client):
        self._schwab = schwab_client
        self._session = session_of(schwab_client)

    @classmethod
    def from_settings(cls, settings: Settings) -> "InvestbotClient":
        return cls(load_client(settings))

    def token_status(self) -> TokenStatus:
        return token_status(self._schwab)

    def _get(self, path: str, params: dict | None = None):
        ensure_fresh(self._schwab)
        return get_json(self._session, path, params)

    def get_account_refs(self) -> list[AccountRef]:
        """Account numbers and the opaque hashes used for per-account calls."""
        return parse_account_numbers(self._get("/trader/v1/accounts/accountNumbers"))

    def get_accounts(self) -> list[Account]:
        """All linked accounts with balances and positions."""
        return parse_accounts(
            self._get("/trader/v1/accounts", {"fields": "positions"})
        )

    def get_quotes(self, symbols: list[str]) -> list[Quote]:
        """Live quotes. Requires the Market Data entitlement."""
        if not symbols:
            return []
        payload = self._get(
            "/marketdata/v1/quotes", {"symbols": ",".join(sorted(set(symbols)))}
        )
        return parse_quotes(payload)

    def get_orders(self, account_hash: str, **params) -> list[dict]:
        """Orders for one account, redacted. Unmodeled in v1."""
        return redact_payload(
            self._get(f"/trader/v1/accounts/{account_hash}/orders", params or {})
        )

    def get_transactions(self, account_hash: str, **params) -> list[dict]:
        """Transactions for one account, redacted. Unmodeled in v1."""
        return redact_payload(
            self._get(f"/trader/v1/accounts/{account_hash}/transactions", params or {})
        )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_client.py -v`
Expected: 5 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/client.py tests/test_client.py
git commit -m "feat: typed read-only Schwab client"
```

---

### Task 10: Risk gate

**Files:**
- Create: `src/investbot/risk.py`, `risk.toml`
- Test: `tests/test_risk.py`

**Interfaces:**
- Consumes: nothing (deliberately standalone and pure)
- Produces: `ProposedOrder`, `RiskLimits`, `Decision`, `RiskGate`, `load_limits(path) -> RiskLimits`

**This component ships unwired.** No order-placement code exists in v1, so it gates nothing yet. It is built and exhaustively tested now precisely because it is the component whose bugs cost real money — the brake goes in before the accelerator.

It **fails closed** in every ambiguous case: an empty allowlist permits nothing, and unknown asset types are refused.

- [ ] **Step 1: Write `risk.toml`**

```toml
# Trading limits. Every proposed order must pass all of these.
# Deliberately restrictive: this file is a brake, not a throttle.

# Only these symbols may ever be traded. An empty list permits nothing.
allowed_symbols = ["VTI", "VXUS", "BND"]

# Maximum dollar value of any single order.
max_order_value = "5000"

# No single position may exceed this fraction of the portfolio after the order.
max_position_pct = "0.03"

# Maximum orders placed in one calendar day.
max_orders_per_day = 5

# Instrument classes. All disabled until explicitly enabled.
allow_options = false
allow_margin = false
allow_short = false
```

- [ ] **Step 2: Write the failing test**

```python
# tests/test_risk.py
from decimal import Decimal

import pytest

from investbot.risk import Decision, ProposedOrder, RiskGate, RiskLimits, load_limits

LIMITS = RiskLimits(
    allowed_symbols=frozenset({"VTI", "BND"}),
    max_order_value=Decimal("5000"),
    max_position_pct=Decimal("0.03"),
    max_orders_per_day=5,
    allow_options=False,
    allow_margin=False,
    allow_short=False,
)


def order(symbol="VTI", side="BUY", quantity="10", price="100", asset_type="EQUITY"):
    return ProposedOrder(
        symbol=symbol,
        side=side,
        quantity=Decimal(quantity),
        estimated_price=Decimal(price),
        asset_type=asset_type,
    )


def evaluate(o, portfolio_value="1000000", existing="0", orders_today=0):
    return RiskGate(LIMITS).evaluate(
        o,
        portfolio_value=Decimal(portfolio_value),
        existing_position_value=Decimal(existing),
        orders_today=orders_today,
    )


def test_compliant_order_is_allowed():
    assert evaluate(order()).allowed


def test_symbol_not_on_allowlist_is_refused():
    decision = evaluate(order(symbol="TSLA"))
    assert not decision.allowed
    assert any("allowlist" in r for r in decision.reasons)


def test_empty_allowlist_permits_nothing():
    limits = RiskLimits(
        allowed_symbols=frozenset(),
        max_order_value=Decimal("5000"),
        max_position_pct=Decimal("1"),
        max_orders_per_day=5,
        allow_options=False,
        allow_margin=False,
        allow_short=False,
    )
    decision = RiskGate(limits).evaluate(
        order(),
        portfolio_value=Decimal("1000000"),
        existing_position_value=Decimal("0"),
        orders_today=0,
    )
    assert not decision.allowed


def test_order_value_over_cap_is_refused():
    decision = evaluate(order(quantity="100", price="100"))  # $10,000
    assert not decision.allowed
    assert any("order value" in r for r in decision.reasons)


def test_order_value_exactly_at_cap_is_allowed():
    assert evaluate(order(quantity="50", price="100")).allowed  # exactly $5,000


def test_resulting_position_over_pct_cap_is_refused():
    # $1,000 order + $29,500 existing = $30,500 of a $1,000,000 portfolio > 3%
    decision = evaluate(order(quantity="10", price="100"), existing="29500")
    assert not decision.allowed
    assert any("position" in r for r in decision.reasons)


def test_daily_order_cap_is_enforced():
    decision = evaluate(order(), orders_today=5)
    assert not decision.allowed
    assert any("daily" in r for r in decision.reasons)


def test_options_refused_when_disabled():
    decision = evaluate(order(asset_type="OPTION"))
    assert not decision.allowed
    assert any("option" in r.lower() for r in decision.reasons)


def test_short_sale_refused_when_disabled():
    decision = evaluate(order(side="SELL_SHORT"))
    assert not decision.allowed
    assert any("short" in r.lower() for r in decision.reasons)


def test_unknown_asset_type_fails_closed():
    decision = evaluate(order(asset_type="CRYPTO_FUTURE"))
    assert not decision.allowed


def test_zero_portfolio_value_fails_closed():
    decision = evaluate(order(), portfolio_value="0")
    assert not decision.allowed


def test_non_positive_quantity_is_refused():
    assert not evaluate(order(quantity="0")).allowed
    assert not evaluate(order(quantity="-5")).allowed


def test_all_violations_are_reported_not_just_the_first():
    decision = evaluate(order(symbol="TSLA", quantity="1000", price="100"), orders_today=99)
    assert not decision.allowed
    assert len(decision.reasons) >= 3


def test_load_limits_reads_risk_toml(tmp_path):
    path = tmp_path / "risk.toml"
    path.write_text(
        'allowed_symbols = ["VTI"]\n'
        'max_order_value = "1000"\n'
        'max_position_pct = "0.05"\n'
        "max_orders_per_day = 2\n"
        "allow_options = false\n"
        "allow_margin = false\n"
        "allow_short = false\n"
    )
    limits = load_limits(path)
    assert limits.allowed_symbols == frozenset({"VTI"})
    assert limits.max_order_value == Decimal("1000")
    assert isinstance(limits.max_position_pct, Decimal)
```

- [ ] **Step 3: Run the test to verify it fails**

Run: `uv run pytest tests/test_risk.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.risk'`

- [ ] **Step 4: Implement `risk.py`**

```python
# src/investbot/risk.py
"""The risk gate: a pure, exhaustively tested brake on proposed orders.

Nothing in v1 calls this. It exists first so that when order placement is
added it cannot be added without a tested gate already in front of it.

Every ambiguous case fails closed.
"""
import tomllib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

#: Asset types the gate understands. Anything else is refused.
KNOWN_ASSET_TYPES = frozenset({"EQUITY", "ETF", "MUTUAL_FUND", "OPTION"})

#: Order sides the gate understands.
SHORT_SIDES = frozenset({"SELL_SHORT", "BUY_TO_COVER"})
KNOWN_SIDES = frozenset({"BUY", "SELL"}) | SHORT_SIDES

ZERO = Decimal("0")


@dataclass(frozen=True)
class ProposedOrder:
    symbol: str
    side: str
    quantity: Decimal
    estimated_price: Decimal
    asset_type: str = "EQUITY"

    @property
    def estimated_value(self) -> Decimal:
        return self.quantity * self.estimated_price


@dataclass(frozen=True)
class RiskLimits:
    allowed_symbols: frozenset[str]
    max_order_value: Decimal
    max_position_pct: Decimal
    max_orders_per_day: int
    allow_options: bool
    allow_margin: bool
    allow_short: bool


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reasons: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return self.allowed


class RiskGate:
    """Evaluates a proposed order against declared limits."""

    def __init__(self, limits: RiskLimits):
        self._limits = limits

    def evaluate(
        self,
        order: ProposedOrder,
        *,
        portfolio_value: Decimal,
        existing_position_value: Decimal,
        orders_today: int,
    ) -> Decision:
        """Return a Decision listing every violated limit, not just the first."""
        limits = self._limits
        reasons: list[str] = []

        if order.quantity <= ZERO:
            reasons.append(f"quantity must be positive, got {order.quantity}")

        if portfolio_value <= ZERO:
            reasons.append("portfolio value is zero or unknown; cannot size the order")

        if order.symbol not in limits.allowed_symbols:
            reasons.append(f"{order.symbol} is not on the allowlist")

        if order.asset_type not in KNOWN_ASSET_TYPES:
            reasons.append(f"unknown asset type {order.asset_type}")
        elif order.asset_type == "OPTION" and not limits.allow_options:
            reasons.append("options trading is disabled")

        if order.side not in KNOWN_SIDES:
            reasons.append(f"unknown order side {order.side}")
        elif order.side in SHORT_SIDES and not limits.allow_short:
            reasons.append("short selling is disabled")

        if order.estimated_value > limits.max_order_value:
            reasons.append(
                f"order value {order.estimated_value} exceeds cap {limits.max_order_value}"
            )

        if portfolio_value > ZERO:
            resulting = existing_position_value + order.estimated_value
            resulting_pct = resulting / portfolio_value
            if resulting_pct > limits.max_position_pct:
                reasons.append(
                    f"resulting position {resulting_pct:.4f} exceeds "
                    f"max position fraction {limits.max_position_pct}"
                )

        if orders_today >= limits.max_orders_per_day:
            reasons.append(
                f"daily order cap reached ({orders_today}/{limits.max_orders_per_day})"
            )

        return Decision(allowed=not reasons, reasons=tuple(reasons))


def load_limits(path: Path) -> RiskLimits:
    """Load limits from a TOML file. Money values are strings to stay Decimal."""
    data = tomllib.loads(Path(path).read_text())
    return RiskLimits(
        allowed_symbols=frozenset(data.get("allowed_symbols", [])),
        max_order_value=Decimal(str(data["max_order_value"])),
        max_position_pct=Decimal(str(data["max_position_pct"])),
        max_orders_per_day=int(data["max_orders_per_day"]),
        allow_options=bool(data.get("allow_options", False)),
        allow_margin=bool(data.get("allow_margin", False)),
        allow_short=bool(data.get("allow_short", False)),
    )
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest tests/test_risk.py -v`
Expected: 14 passed

- [ ] **Step 6: Commit**

```bash
git add src/investbot/risk.py risk.toml tests/test_risk.py
git commit -m "feat: risk gate (tested, unwired until execution ships)"
```

---

### Task 11: Read-only CLI commands

**Files:**
- Modify: `src/investbot/cli.py`
- Test: `tests/test_cli_read.py`

**Interfaces:**
- Consumes: `InvestbotClient` (Task 9), `analytics` (Task 8)
- Produces: CLI commands `positions`, `balances`, `quotes`, `allocation`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_cli_read.py
from decimal import Decimal
from types import SimpleNamespace

from typer.testing import CliRunner

from investbot import cli
from investbot.models import Account, Balances, Instrument, Position

runner = CliRunner()


def sample_account():
    return Account(
        account_number="123456789",
        account_type="MARGIN",
        balances=Balances(
            cash_balance=Decimal("1000"),
            liquidation_value=Decimal("10000"),
            buying_power=Decimal("2000"),
            equity=Decimal("9000"),
        ),
        positions=[
            Position(
                instrument=Instrument(symbol="VTI", asset_type="EQUITY"),
                long_quantity=Decimal("10"),
                short_quantity=Decimal("0"),
                average_price=Decimal("200"),
                market_value=Decimal("2500"),
                current_day_profit_loss=Decimal("15"),
                long_open_profit_loss=Decimal("500"),
            )
        ],
    )


def patch_client(monkeypatch, accounts=None):
    fake = SimpleNamespace(
        get_accounts=lambda: accounts if accounts is not None else [sample_account()],
        get_quotes=lambda symbols: [],
    )
    monkeypatch.setattr(cli, "load_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(cli.InvestbotClient, "from_settings", staticmethod(lambda s: fake))


def test_positions_lists_holdings(monkeypatch):
    patch_client(monkeypatch)
    result = runner.invoke(cli.app, ["positions"])
    assert result.exit_code == 0
    assert "VTI" in result.stdout


def test_positions_never_prints_full_account_number(monkeypatch):
    patch_client(monkeypatch)
    result = runner.invoke(cli.app, ["positions"])
    assert "123456789" not in result.stdout
    assert "****6789" in result.stdout


def test_balances_shows_liquidation_value(monkeypatch):
    patch_client(monkeypatch)
    result = runner.invoke(cli.app, ["balances"])
    assert result.exit_code == 0
    assert "10000" in result.stdout


def test_allocation_shows_percentages(monkeypatch):
    patch_client(monkeypatch)
    result = runner.invoke(cli.app, ["allocation"])
    assert result.exit_code == 0
    assert "VTI" in result.stdout
    assert "%" in result.stdout


def test_empty_portfolio_does_not_crash(monkeypatch):
    empty = Account(
        account_number="1", account_type="CASH",
        balances=Balances(), positions=[],
    )
    patch_client(monkeypatch, accounts=[empty])
    result = runner.invoke(cli.app, ["allocation"])
    assert result.exit_code == 0
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_cli_read.py -v`
Expected: FAIL — `AttributeError` / no such command `positions`

- [ ] **Step 3: Add read commands to `cli.py`**

Add these imports at the top of `src/investbot/cli.py`:

```python
from .analytics import allocation_by_asset_type, allocation_by_symbol, cash_drag
from .client import InvestbotClient
```

Append these commands:

```python
def _client():
    """Build a client, turning investbot errors into clean CLI exits."""
    try:
        return InvestbotClient.from_settings(load_settings())
    except InvestbotError as exc:
        typer.echo(str(exc))
        raise typer.Exit(1)


@app.command()
def positions() -> None:
    """List holdings across all linked accounts."""
    client = _client()
    for account in client.get_accounts():
        typer.echo(f"\nAccount {account.display_number} ({account.account_type})")
        if not account.positions:
            typer.echo("  (no positions)")
            continue
        typer.echo(f"  {'SYMBOL':<10}{'QTY':>12}{'VALUE':>14}{'UNREAL P/L':>14}")
        for position in sorted(
            account.positions, key=lambda p: p.market_value, reverse=True
        ):
            typer.echo(
                f"  {position.symbol:<10}{position.quantity:>12}"
                f"{position.market_value:>14,.2f}{position.unrealized_pl:>14,.2f}"
            )


@app.command()
def balances() -> None:
    """Show cash, equity, and buying power per account."""
    client = _client()
    for account in client.get_accounts():
        balance = account.balances
        typer.echo(f"\nAccount {account.display_number} ({account.account_type})")
        typer.echo(f"  Liquidation value : {balance.liquidation_value:,.2f}")
        typer.echo(f"  Cash balance      : {balance.cash_balance:,.2f}")
        typer.echo(f"  Buying power      : {balance.buying_power:,.2f}")
        typer.echo(f"  Cash drag         : {cash_drag(account) * 100:.2f}%")


@app.command()
def allocation() -> None:
    """Show allocation by symbol and by asset type."""
    client = _client()
    for account in client.get_accounts():
        typer.echo(f"\nAccount {account.display_number}")
        by_symbol = allocation_by_symbol(account.positions)
        if not by_symbol:
            typer.echo("  (no positions)")
            continue
        typer.echo("  By symbol:")
        for symbol, fraction in sorted(
            by_symbol.items(), key=lambda kv: kv[1], reverse=True
        ):
            typer.echo(f"    {symbol:<10}{fraction * 100:>8.2f}%")
        typer.echo("  By asset type:")
        for asset_type, fraction in sorted(
            allocation_by_asset_type(account.positions).items(),
            key=lambda kv: kv[1],
            reverse=True,
        ):
            typer.echo(f"    {asset_type:<14}{fraction * 100:>8.2f}%")


@app.command()
def quotes(symbols: list[str] = typer.Argument(..., help="Ticker symbols")) -> None:
    """Fetch live quotes. Requires the Market Data entitlement."""
    client = _client()
    for quote in client.get_quotes(symbols):
        typer.echo(
            f"{quote.symbol:<10}{quote.last_price:>12,.2f}"
            f"{quote.net_percent_change:>9.2f}%"
        )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_cli_read.py -v`
Expected: 5 passed

- [ ] **Step 5: Verify against your real account**

```bash
uv run investbot positions
uv run investbot balances
uv run investbot allocation
```

Confirm the numbers match what Schwab's website shows, and that no full account number appears anywhere in the output.

- [ ] **Step 6: Commit**

```bash
git add src/investbot/cli.py tests/test_cli_read.py
git commit -m "feat: read-only CLI commands"
```

---

### Task 12: MCP server

**Files:**
- Create: `src/investbot/mcp_server.py`, `.mcp.json`
- Test: `tests/test_mcp_server.py`

**Interfaces:**
- Consumes: `InvestbotClient`, `analytics`
- Produces: `server: MCPServer` with tools `token_status`, `get_positions`, `get_balances`, `get_allocation`, `get_quotes`; `main()` entry point.

**API note:** mcp 2.0.0 uses `from mcp.server import MCPServer`. `FastMCP` does not exist in this version. This was verified against the installed package.

Tools return plain dicts. On failure they return `{"error": ...}` rather than raising, so Claude sees why a call failed instead of an empty result it might reason over.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_mcp_server.py
import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

import pytest

from investbot import mcp_server
from investbot.auth import TokenStatus
from investbot.errors import TokenExpiredError
from investbot.models import Account, Balances, Instrument, Position

UTC = dt.timezone.utc


def sample_account():
    return Account(
        account_number="123456789",
        account_type="MARGIN",
        balances=Balances(
            cash_balance=Decimal("1000"), liquidation_value=Decimal("10000")
        ),
        positions=[
            Position(
                instrument=Instrument(symbol="VTI", asset_type="EQUITY"),
                long_quantity=Decimal("10"),
                short_quantity=Decimal("0"),
                average_price=Decimal("200"),
                market_value=Decimal("2500"),
                current_day_profit_loss=Decimal("15"),
                long_open_profit_loss=Decimal("500"),
            )
        ],
    )


def patch_client(monkeypatch, **overrides):
    fake = SimpleNamespace(
        get_accounts=lambda: [sample_account()],
        get_quotes=lambda symbols: [],
        token_status=lambda: TokenStatus(
            age=dt.timedelta(days=1),
            expires_at=dt.datetime.now(UTC) + dt.timedelta(days=6),
            remaining=dt.timedelta(days=6),
        ),
    )
    for key, value in overrides.items():
        setattr(fake, key, value)
    monkeypatch.setattr(mcp_server, "_get_client", lambda: fake)
    return fake


def test_get_positions_returns_structured_data(monkeypatch):
    patch_client(monkeypatch)
    result = mcp_server.get_positions()
    assert result["accounts"][0]["positions"][0]["symbol"] == "VTI"


def test_positions_are_json_serializable(monkeypatch):
    import json

    patch_client(monkeypatch)
    json.dumps(mcp_server.get_positions())  # must not raise on Decimal


def test_account_numbers_are_redacted(monkeypatch):
    import json

    patch_client(monkeypatch)
    assert "123456789" not in json.dumps(mcp_server.get_positions())


def test_errors_are_returned_not_raised(monkeypatch):
    def boom():
        raise TokenExpiredError("token is dead")

    patch_client(monkeypatch, get_accounts=boom)
    result = mcp_server.get_positions()
    assert "error" in result
    assert "token is dead" in result["error"]


def test_token_status_tool_reports_remaining_time(monkeypatch):
    patch_client(monkeypatch)
    result = mcp_server.token_status()
    assert result["hours_remaining"] == pytest.approx(144, abs=1)
    assert result["needs_reauth_soon"] is False


def test_allocation_tool_returns_percentages(monkeypatch):
    patch_client(monkeypatch)
    result = mcp_server.get_allocation()
    assert result["accounts"][0]["by_symbol"]["VTI"] == pytest.approx(1.0)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_mcp_server.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.mcp_server'`

- [ ] **Step 3: Implement `mcp_server.py`**

```python
# src/investbot/mcp_server.py
"""MCP tools exposing the portfolio to Claude.

Everything here is read-only. Money crosses the MCP boundary as float
because JSON has no decimal type -- Decimal is preserved everywhere the
arithmetic happens, and converted only at this outermost display edge.
"""
from decimal import Decimal

from mcp.server import MCPServer

from .analytics import (
    allocation_by_asset_type,
    allocation_by_symbol,
    cash_drag,
    concentration,
    largest_movers,
)
from .client import InvestbotClient
from .config import load_settings
from .errors import InvestbotError

server = MCPServer(name="investbot", version="0.1.0")


def _get_client() -> InvestbotClient:
    return InvestbotClient.from_settings(load_settings())


def _f(value: Decimal) -> float:
    """Convert Decimal to float at the JSON boundary only."""
    return float(value)


def _handle(fn):
    """Return structured errors so Claude sees why a call failed."""
    try:
        return fn()
    except InvestbotError as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


@server.tool()
def token_status() -> dict:
    """Report how much life the Schwab refresh token has left."""

    def run():
        status = _get_client().token_status()
        return {
            "expires_at": status.expires_at.isoformat(),
            "hours_remaining": status.remaining.total_seconds() / 3600,
            "is_expired": status.is_expired,
            "needs_reauth_soon": status.needs_reauth_soon,
            "summary": status.describe(),
        }

    return _handle(run)


@server.tool()
def get_positions() -> dict:
    """List all holdings with quantity, market value, and unrealized P/L."""

    def run():
        return {
            "accounts": [
                {
                    "account": account.display_number,
                    "type": account.account_type,
                    "positions": [
                        {
                            "symbol": p.symbol,
                            "asset_type": p.instrument.asset_type,
                            "quantity": _f(p.quantity),
                            "average_price": _f(p.average_price),
                            "market_value": _f(p.market_value),
                            "unrealized_pl": _f(p.unrealized_pl),
                            "day_pl": _f(p.current_day_profit_loss),
                        }
                        for p in sorted(
                            account.positions,
                            key=lambda p: p.market_value,
                            reverse=True,
                        )
                    ],
                }
                for account in _get_client().get_accounts()
            ]
        }

    return _handle(run)


@server.tool()
def get_balances() -> dict:
    """Cash, equity, buying power, and cash drag per account."""

    def run():
        return {
            "accounts": [
                {
                    "account": account.display_number,
                    "type": account.account_type,
                    "liquidation_value": _f(account.balances.liquidation_value),
                    "cash_balance": _f(account.balances.cash_balance),
                    "buying_power": _f(account.balances.buying_power),
                    "cash_drag": _f(cash_drag(account)),
                }
                for account in _get_client().get_accounts()
            ]
        }

    return _handle(run)


@server.tool()
def get_allocation() -> dict:
    """Allocation by symbol and asset type, concentration, and top movers."""

    def run():
        accounts = []
        for account in _get_client().get_accounts():
            accounts.append(
                {
                    "account": account.display_number,
                    "by_symbol": {
                        k: _f(v) for k, v in allocation_by_symbol(account.positions).items()
                    },
                    "by_asset_type": {
                        k: _f(v)
                        for k, v in allocation_by_asset_type(account.positions).items()
                    },
                    "top5_concentration": _f(concentration(account.positions, top_n=5)),
                    "largest_movers": [
                        {"symbol": p.symbol, "day_pl": _f(p.current_day_profit_loss)}
                        for p in largest_movers(account.positions, limit=5)
                    ],
                }
            )
        return {"accounts": accounts}

    return _handle(run)


@server.tool()
def get_quotes(symbols: list[str]) -> dict:
    """Live quotes for the given symbols. Requires the Market Data entitlement."""

    def run():
        return {
            "quotes": [
                {
                    "symbol": q.symbol,
                    "last_price": _f(q.last_price),
                    "bid_price": _f(q.bid_price),
                    "ask_price": _f(q.ask_price),
                    "net_percent_change": _f(q.net_percent_change),
                    "total_volume": q.total_volume,
                }
                for q in _get_client().get_quotes(symbols)
            ]
        }

    return _handle(run)


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_mcp_server.py -v`
Expected: 6 passed

- [ ] **Step 5: Register the server**

Create `.mcp.json`:

```json
{
  "mcpServers": {
    "investbot": {
      "command": "uv",
      "args": ["run", "python", "-m", "investbot.mcp_server"]
    }
  }
}
```

- [ ] **Step 6: Verify the server starts**

Run: `uv run python -c "from investbot.mcp_server import server; print(len(server._tool_manager.list_tools()))"`
Expected: `5`

If that private attribute does not exist in mcp 2.0.0, use `uv run python -c "import asyncio; from investbot.mcp_server import server; print(len(asyncio.run(server.list_tools())))"` instead.

- [ ] **Step 7: Commit**

```bash
git add src/investbot/mcp_server.py .mcp.json tests/test_mcp_server.py
git commit -m "feat: MCP server exposing portfolio to Claude"
```

---

### Task 13: Contract test, boundary enforcement, and README

**Files:**
- Create: `tests/test_boundaries.py`, `tests/contract/test_live.py`, `README.md`

**Interfaces:**
- Consumes: everything
- Produces: the tripwire that detects Schwab API drift and schwab-py staleness

- [ ] **Step 1: Write the boundary test**

```python
# tests/test_boundaries.py
"""Architectural invariants that must not silently erode."""
import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "investbot"


def test_schwab_py_is_only_imported_in_auth():
    """schwab-py stays behind the auth boundary so it can be replaced."""
    offenders = []
    for path in SRC.glob("*.py"):
        if path.name == "auth.py":
            continue
        text = path.read_text()
        if re.search(r"^\s*(from|import)\s+schwab\b", text, re.MULTILINE):
            offenders.append(path.name)
    assert offenders == [], f"schwab-py imported outside auth.py: {offenders}"


def test_no_order_placement_code_exists():
    """v1 is read-only. No POST/PUT/DELETE anywhere."""
    offenders = []
    for path in SRC.glob("*.py"):
        text = path.read_text()
        for verb in ("session.post", "session.put", "session.delete", "place_order"):
            if verb in text:
                offenders.append(f"{path.name}:{verb}")
    assert offenders == [], f"write operations found in a read-only release: {offenders}"


def test_response_json_is_never_used_for_money():
    """.json() yields floats; money must go through parse_float=Decimal."""
    offenders = [
        path.name for path in SRC.glob("*.py") if ".json()" in path.read_text()
    ]
    assert offenders == [], f"use json.loads(..., parse_float=Decimal) instead: {offenders}"
```

- [ ] **Step 2: Run it**

Run: `uv run pytest tests/test_boundaries.py -v`
Expected: 3 passed

- [ ] **Step 3: Write the contract test**

```python
# tests/contract/test_live.py
"""Live read-only calls against the real Schwab API.

Deselected by default. Run deliberately:

    uv run pytest -m contract -v

This is the tripwire for Schwab API drift and for schwab-py going stale.
It only reads; it never places an order.
"""
import pytest

from investbot.client import InvestbotClient
from investbot.config import load_settings

pytestmark = pytest.mark.contract


@pytest.fixture(scope="module")
def client():
    return InvestbotClient.from_settings(load_settings())


def test_token_is_still_valid(client):
    status = client.token_status()
    assert not status.is_expired, "Run `investbot auth` before the contract tests."


def test_account_refs_parse(client):
    refs = client.get_account_refs()
    assert refs, "No linked accounts returned."
    assert all(ref.hash_value for ref in refs)


def test_accounts_and_positions_still_parse(client):
    """Fails if Schwab changed a field name our models depend on."""
    accounts = client.get_accounts()
    assert accounts
    for account in accounts:
        assert account.balances.liquidation_value is not None
        for position in account.positions:
            assert position.symbol


def test_quotes_still_parse(client):
    """Skips cleanly if the app lacks the Market Data entitlement."""
    from investbot.errors import AuthError

    accounts = client.get_accounts()
    symbols = [p.symbol for a in accounts for p in a.positions][:5]
    if not symbols:
        pytest.skip("No positions to quote.")
    try:
        quotes = client.get_quotes(symbols)
    except AuthError:
        pytest.skip("Market Data entitlement not approved for this app.")
    assert quotes
```

- [ ] **Step 4: Verify the contract test is excluded by default, then run it explicitly**

```bash
uv run pytest -v          # must NOT run tests/contract
uv run pytest -m contract -v   # runs against your live account
```

Expected: the first command collects zero contract tests; the second passes (or skips quotes).

- [ ] **Step 5: Write `README.md`**

````markdown
# investbot

Read-only inspection of a Charles Schwab portfolio, exposed to Claude via MCP.

## Setup

1. Register an app at [developer.schwab.com](https://developer.schwab.com) with
   callback URL `https://127.0.0.1:8182`. You need the **Accounts and Trading**
   entitlement; **Market Data** is additionally required for quotes.
2. `cp .env.example .env` and fill in your app key and secret.
3. `uv sync`
4. `uv run investbot auth`

## The 7-day limit

Schwab refresh tokens expire exactly 7 days after creation and cannot be
extended. Re-authorization requires a browser login — there is no way around
this. Check remaining life with:

```bash
uv run investbot token
```

Any operation started with an expired token aborts before doing anything,
so a scheduled run can never half-complete.

## Commands

| Command | Purpose |
|---|---|
| `investbot auth` | Authorize in a browser; resets the 7-day clock |
| `investbot token` | Report remaining token life |
| `investbot positions` | Holdings with value and unrealized P/L |
| `investbot balances` | Cash, equity, buying power, cash drag |
| `investbot allocation` | Allocation by symbol and asset type |
| `investbot quotes VTI BND` | Live quotes |

## Testing

```bash
uv run pytest              # offline; never touches the network
uv run pytest -m contract  # live read-only calls against your account
```

Run the contract tests after any dependency bump — they detect Schwab API
drift and schwab-py going stale.

## Scope

v1 is **read-only**. There is no order-placement code anywhere, enforced by
`tests/test_boundaries.py`. `risk.py` is a fully tested risk gate that ships
unwired, so order placement cannot later be added without a gate in front of it.

Not yet built: strategies, backtesting, order execution, streaming quotes.
````

- [ ] **Step 6: Run the full suite**

Run: `uv run pytest -v`
Expected: all tests pass, zero network calls, contract tests deselected.

- [ ] **Step 7: Commit**

```bash
git add tests/test_boundaries.py tests/contract README.md
git commit -m "feat: contract tests, boundary enforcement, and docs"
```

---

## Self-Review

**Spec coverage:**

| Spec requirement | Task |
|---|---|
| Settings / credentials | 1 |
| Error hierarchy | 2 |
| Account redaction at every boundary | 2, 9, 11, 12 |
| auth.py as sole schwab-py importer | 3, enforced in 13 |
| TokenStatus, ensure_fresh, proactive warning | 3, 5 |
| Retry only idempotent GETs, backoff | 4 |
| Decimal money, fail closed on parse | 4, 7, enforced in 13 |
| Positions + balances | 7, 9, 11, 12 |
| Live quotes | 9, 11, 12 |
| Orders + transactions | 9 |
| Derived analytics | 8, 11, 12 |
| Risk gate, ships unwired | 10 |
| CLI | 5, 11 |
| MCP server + .mcp.json | 12 |
| No network in default suite | 1 (`addopts`), 13 |
| Opt-in contract test | 13 |
| Token file 0600, outside repo | 1, 3 |
| No order placement in v1 | enforced in 13 |

No gaps.

**Deviation from the spec, and why:** the spec listed `client.py` as owning HTTP. The plan splits transport into `transport.py`. Retry policy and Decimal JSON parsing are the two rules most likely to be violated by accident later, and isolating them makes both independently testable and greppable. `client.py` keeps its stated role of typed endpoint methods.

**Known uncertainty:** the field aliases in Task 7's models reflect Schwab's documented response shape but were not observed against a live account. Task 6 captures real payloads first, and Task 7 Step 4 explicitly instructs that the fixture wins over the model. This is contained, not unresolved.
