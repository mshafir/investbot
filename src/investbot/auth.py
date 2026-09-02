"""The only module that imports schwab-py.

schwab-py owns the OAuth dance, the local HTTPS callback server, and automatic
access-token refresh. Everything else in investbot sees only an authenticated
httpx session and a TokenStatus.
"""
import datetime as dt

import httpx
from schwab.auth import (
    client_from_login_flow,
    client_from_manual_flow,
    client_from_token_file,
)

from .brokers.protocol import TokenStatus  # noqa: F401  (re-exported)
from .config import Settings
from .errors import TokenExpiredError, TokenMissingError

UTC = dt.timezone.utc

#: Schwab refresh tokens expire exactly 7 days after creation and cannot be extended.
REFRESH_TOKEN_LIFETIME = dt.timedelta(days=7)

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


def login_manual(settings: Settings):
    """Authorize without a local browser, for headless or SSH sessions.

    Prints an authorization URL to open elsewhere, then reads the resulting
    redirect URL from stdin. The callback host never has to be reachable from
    this machine -- only the code in the redirected URL matters.
    """
    settings.token_path.parent.mkdir(parents=True, exist_ok=True)
    client = client_from_manual_flow(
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
