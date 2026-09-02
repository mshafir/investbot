# Writing a broker connector

investbot talks to one brokerage through `investbot.brokers.protocol.Broker`.
Schwab is the reference connector (`brokers/schwab/`); `FakeBroker`
(`brokers/fake.py`) is the in-memory one the tests use. The strategies, the
ledger, the tax logic and the execution pipeline never see anything but
the protocol and the neutral models it speaks in. To add yours:

1. Create `src/investbot/brokers/<name>/` with an `__init__.py` exposing a
   class with the nine `Broker` methods, a `from_settings(settings)`
   classmethod that builds it from a stored credential, and an
   `authorize(settings, manual: bool)` classmethod that runs your
   interactive login and returns a broker holding the fresh credential.
2. Map your broker's types onto investbot's vocabulary:
   asset types `EQUITY | COLLECTIVE_INVESTMENT | FIXED_INCOME | MUTUAL_FUND | OPTION`
   (Schwab's names, kept on purpose; ETFs are `COLLECTIVE_INVESTMENT`);
   order statuses in `protocol.ORDER_STATUSES`; sides `BUY | SELL` on
   orders and `Buy | Sell` on trades. Parse money with
   `json.loads(text, parse_float=Decimal)`, never `.json()`.
3. Register it: two lines in `brokers/__init__.py::_register_defaults`, one
   in `REGISTRY` and one in `AUTH_FLOWS`. Users select it with
   `BROKER=<name>` in `.env`.
4. Add a factory to `tests/brokers/test_conformance.py::CONNECTORS`. The
   suite will not pass until your connector does; that is the point. A
   boundary test fails if `REGISTRY`, `AUTH_FLOWS` and `CONNECTORS` name
   different sets.
5. If your broker offers CSV exports, write importers under your package
   the way `schwab/exports.py` does. They are yours; nothing generic
   consumes them, and no live API at any broker exposes lot-level basis.

## The rule that matters

`place_order` attempts exactly once. It returns `Placement` on unambiguous
success, raises `OrderRejectedError` on an unambiguous refusal, and raises
`AmbiguousOutcomeError` for everything else -- a timeout, a 5xx, a dropped
connection, a response you do not recognise. No retry, ever: most brokers
have no idempotency key, and a retried POST is a double execution. If your
transport is HTTP, use `brokers.http.classify` for the status codes; if it
is not, apply the same three-way split. `preview_order` follows the same
rules and may never place.

A boundary test scans every connector's `place_order`, `place`,
`preview_order` and `post_once` for a loop or a call to the retrying GET
helper. The conformance suite counts attempts. Both will fail your PR
before a human reads it.

## What the connector does not do

It does not decide whether to trade, size an order, check a limit, or
touch the ledger. `execute.py` does all of that against the protocol and
aborts the run on an ambiguous outcome; it imports `brokers.protocol` and
nothing under `brokers/schwab/` or `brokers/fake.py`, and a test keeps it
that way. Your connector's job is to speak your broker's wire format and
be honest about what happened.

## What stays outside the seam

- **Redaction.** `Account.display_number`, `AccountRef.display_number` and
  `display_hash` cut identifiers to their last four. Use them for every
  line of output; the raw fields are for API calls only. Put your own
  path-redaction in error messages the way `schwab/transport.py::safe_path`
  does, because an error message is an output boundary.
- **Freshness.** Your `quotes()` returns whatever the wire says with its
  timestamp; `market.validate_quote` judges age against the user's risk
  limits. Refuse a quote you cannot price from (no bid, crossed book) by
  leaving it out of the result.
- **Hours.** `market_hours(day)` returns the regular session or `None`.
  `None` means "do not trade" upstream; never return a guessed window.
- **The 60-day question.** `orders(account, since=)` and
  `transactions(account, since=)` may clamp `since` to what your API will
  answer, as Schwab's does. Say so in a comment.
