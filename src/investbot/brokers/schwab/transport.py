"""HTTP layer for Schwab REST calls.

Only idempotent GETs live here, so retrying is always safe. When order
placement is added later it must NOT reuse this retry path.
"""
import json
import re
import time
from decimal import Decimal
from typing import Any, Callable

from ...errors import (
    APIError,
    AuthError,
    ParseError,
    RateLimitError,
    SchwabServerError,
)

BASE_URL = "https://api.schwabapi.com"

RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})

_BASE_BACKOFF_SECONDS = 0.5

#: Account hashes appear inline in request paths and must never reach an
#: error message, log line, or traceback un-redacted.
_ACCOUNT_HASH_IN_PATH = re.compile(r"(/accounts/)([^/]+)")


def safe_path(path: str) -> str:
    """A request path with any embedded account hash redacted."""
    return _ACCOUNT_HASH_IN_PATH.sub(
        lambda m: m.group(1) + "****" + m.group(2)[-4:], path
    )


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
                    f"Could not parse response from {safe_path(path)}: {exc}"
                ) from exc

        if status in (401, 403):
            raise AuthError(
                f"Schwab rejected the request to {safe_path(path)} with {status}. "
                "The token may be expired or the app may lack this entitlement."
            )

        if status in RETRYABLE_STATUSES and attempt < max_attempts:
            sleep(_backoff_seconds(attempt, response))
            continue

        break

    status = response.status_code
    if status == 429:
        raise RateLimitError(
            f"Rate limited by Schwab on {safe_path(path)} after {max_attempts} attempts."
        )
    if status >= 500:
        raise SchwabServerError(
            f"Schwab server error {status} on {safe_path(path)} "
            f"after {max_attempts} attempts."
        )
    raise APIError(f"Unexpected status {status} from {safe_path(path)}.")
