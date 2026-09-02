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


class OrderRejectedError(InvestbotError):
    """Schwab cleanly refused the order. Nothing was placed; safe to continue."""


class AmbiguousOutcomeError(InvestbotError):
    """An order POST whose outcome is unknown.

    Never retried and never followed by another order: without an idempotency
    key, a retry can double-execute. The run must abort so the next run
    reconciles against Schwab, which is the authoritative record.
    """


class MarketClosedError(InvestbotError):
    """Outside regular hours; a marketable limit price would be stale by open."""


class StaleQuoteError(InvestbotError):
    """The quote is too old or missing a side to price a marketable limit."""


class StaleLedgerError(InvestbotError):
    """The positions export is older than a fill the ledger knows about.

    Every harvest and gains figure would be computed on stale share counts,
    and a confidently wrong tax number is worse than no number.
    """

    def __init__(self, as_of, latest):
        self.as_of, self.latest = as_of, latest
        dated = f"is dated {as_of}" if as_of else "has never been imported"
        super().__init__(
            f"Positions export {dated} but the ledger knows of activity on "
            f"{latest}. Every harvest and gains figure would be computed on stale "
            "share counts. Re-export positions from the broker and run "
            "`investbot import-positions`, or pass --stale-ok to see the numbers "
            "with a warning."
        )
