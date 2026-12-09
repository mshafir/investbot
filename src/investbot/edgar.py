"""The only module that touches SEC EDGAR.

Holdings come from N-PORT-P filings rather than per-issuer holdings files:
one XML schema covers every registered fund, where scraping would need one
adapter per issuer behind undocumented URLs. Confining EDGAR here means a
shape change costs one file, exactly as schwab-py is confined to auth.py
and yfinance to yahoo.py.
"""
import os
import datetime as dt
import json
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

import httpx

from .errors import InvestbotError, ParseError

#: N-PORT uses a default namespace. `{*}` matches any namespace, which keeps
#: the parser working if the SEC revises the schema URI.
_ANY = "{*}"

#: N-PORT writes a placeholder STRING for a missing identifier rather than
#: omitting the element. Taken at face value these are identities: a live
#: SUSL filing had 42 unrelated companies -- Oklo, Axon, Baker Hughes, CBRE
#: -- all carrying lei "N/A", which collapsed them into a single issuer and
#: inflated its measured overlap with SUSC to 24%. Identifier fields are
#: normalized to None here, where the wire format is owned.
_PLACEHOLDER_IDENTIFIERS = frozenset({"N/A", "NA", "N.A.", "NONE", "NULL", ""})


def _identifier(value: str | None) -> str | None:
    """An identifier, with the filing's placeholders normalized to None."""
    if value is None:
        return None
    cleaned = value.strip()
    if cleaned.upper() in _PLACEHOLDER_IDENTIFIERS:
        return None
    # An all-zero or all-X CUSIP/ISIN is a filler, not an issuer prefix.
    if set(cleaned) <= {"0"} or set(cleaned.upper()) <= {"X"}:
        return None
    return cleaned


@dataclass(frozen=True)
class Holding:
    """One line of a fund's portfolio, as the filing reports it."""

    name: str
    cusip: str | None
    isin: str | None
    lei: str | None
    value_usd: float
    #: PERCENT, not a fraction, and of NET assets while holdings total GROSS.
    #: A live filing's 1,426 holdings summed to 104.89. Never divide by 100
    #: and never assume this column sums to anything in particular.
    pct_value: float
    asset_cat: str | None
    issuer_cat: str | None
    country: str | None


def _text(element, tag: str) -> str | None:
    """Child text, with blanks normalized to None.

    An empty string and an absent field both mean "the filing does not tell
    us"; they must not be distinguishable only by accident.
    """
    value = element.findtext(f"{_ANY}{tag}")
    if value is None:
        return None
    value = value.strip()
    return value or None


def _float(element, tag: str) -> float:
    raw = _text(element, tag)
    if raw is None:
        raise ParseError(f"N-PORT holding is missing required field <{tag}>.")
    try:
        return float(raw)
    except ValueError as exc:
        raise ParseError(f"N-PORT <{tag}> is not a number: {raw!r}") from exc


def _isin(element) -> str | None:
    node = element.find(f"{_ANY}identifiers/{_ANY}isin")
    if node is None:
        return None
    return _identifier(node.get("value"))


def parse_nport(xml_text: str) -> tuple[str, dt.date, list[Holding]]:
    """Parse one N-PORT-P filing into ``(series_id, report_period, holdings)``.

    Fails closed: a document that does not parse, or that reports no
    holdings, raises rather than returning an empty fund.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ParseError(f"Could not parse N-PORT document: {exc}") from exc

    series_id = root.findtext(f".//{_ANY}seriesId")
    period_text = root.findtext(f".//{_ANY}repPdDate")
    if not series_id or not period_text:
        raise ParseError("N-PORT document has no seriesId or repPdDate.")

    try:
        period = dt.date.fromisoformat(period_text.strip())
    except ValueError as exc:
        raise ParseError(f"N-PORT repPdDate is not a date: {period_text!r}") from exc

    holdings = []
    for node in root.findall(f".//{_ANY}invstOrSec"):
        name = _text(node, "name") or _text(node, "title")
        if name is None:
            raise ParseError("N-PORT holding has neither <name> nor <title>.")
        holdings.append(
            Holding(
                name=name,
                cusip=_identifier(_text(node, "cusip")),
                isin=_isin(node),
                lei=_identifier(_text(node, "lei")),
                value_usd=_float(node, "valUSD"),
                pct_value=_float(node, "pctVal"),
                asset_cat=_text(node, "assetCat"),
                issuer_cat=_text(node, "issuerCat"),
                country=_text(node, "invCountry"),
            )
        )

    if not holdings:
        raise ParseError(
            f"N-PORT filing for {series_id.strip()} reports no holdings. An "
            "empty list would read as a fund that holds nothing."
        )
    return series_id.strip(), period, holdings


CACHE_DIR = Path(os.environ.get("INVESTBOT_CACHE_DIR", ".cache")) / "edgar"

SEC_HOST = "https://www.sec.gov"
FUND_TICKERS_URL = f"{SEC_HOST}/files/company_tickers_mf.json"

#: EDGAR requires a User-Agent carrying contact information and will refuse
#: requests without one. It permits 10 requests/second; nine funds at two
#: requests each is nowhere near that.
#:
#: The contact is the USER'S, read from the environment. It was once
#: hardcoded to the maintainer's address, which shipped that address in the
#: package and attributed every user's traffic to one person.
CONTACT_ENV = "INVESTBOT_EDGAR_CONTACT"


def user_agent() -> str:
    contact = os.environ.get(CONTACT_ENV, "").strip()
    if not contact:
        raise InvestbotError(
            f"EDGAR requests must identify you. Set {CONTACT_ENV} to your "
            "email address (SEC policy: a real contact, not a placeholder). "
            "In .env: " + CONTACT_ENV + "=you@example.com"
        )
    return f"investbot ({contact})"


@dataclass(frozen=True)
class FundHoldings:
    symbol: str
    series_id: str
    report_period: dt.date
    holdings: tuple[Holding, ...]


#: EDGAR returns a transient 503 under load -- browse-edgar did so mid-run
#: on 2026-08-25. Retrying is safe here and ONLY here: every EDGAR request
#: is an idempotent GET of an immutable public document. This is not a
#: general-purpose retry, and nothing that writes may ever reuse it.
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
_MAX_ATTEMPTS = 4
_BASE_BACKOFF_SECONDS = 1.0


def _default_fetch(url: str, *, sleep=time.sleep) -> str:
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        response = httpx.get(
            url,
            headers={"User-Agent": user_agent()},
            timeout=30.0,
            follow_redirects=True,
        )
        if response.status_code in _RETRY_STATUSES and attempt < _MAX_ATTEMPTS:
            sleep(_BASE_BACKOFF_SECONDS * (2 ** (attempt - 1)))
            continue
        response.raise_for_status()
        return response.text
    response.raise_for_status()
    return response.text


def ticker_to_cik_series(
    symbol: str, *, fetch=None, cache_dir: Path = CACHE_DIR
) -> tuple[str, str] | None:
    """``(cik, series_id)`` for a fund ticker, or None if it is not listed.

    Both halves are needed and they are not interchangeable: the filing
    index is queried by SERIES, while the archive path that actually holds
    the document is addressed by CIK.

    None is a real answer, not an error: the SEC's index omits some live
    funds (ETHO is absent as of 2026-08-25). Callers report that as an
    unresolved symbol rather than as a fund holding nothing.
    """
    fetch = fetch or _default_fetch
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / "fund_tickers.json"

    if path.exists():
        raw = path.read_text()
    else:
        raw = fetch(FUND_TICKERS_URL)
        path.write_text(raw)

    try:
        rows = json.loads(raw)["data"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ParseError(f"Could not parse the SEC fund ticker index: {exc}") from exc

    for row in rows:
        if row[3] == symbol:
            return str(row[0]), str(row[1])
    return None


def ticker_to_series(
    symbol: str, *, fetch=None, cache_dir: Path = CACHE_DIR
) -> str | None:
    """The SEC series id for a fund ticker, or None if it is not listed."""
    found = ticker_to_cik_series(symbol, fetch=fetch, cache_dir=cache_dir)
    return found[1] if found else None


def _latest_accession(series_id: str, *, fetch) -> str | None:
    """The newest NPORT-P accession number for a series.

    `count` must be one of 10, 20, ... 100, 500: anything else is a 400
    ("Invalid count"). It was 5 until 2026-12-09, when EDGAR started
    enforcing that and every look-through failed.
    """
    url = (
        f"{SEC_HOST}/cgi-bin/browse-edgar?action=getcompany&CIK={series_id}"
        "&type=NPORT-P&dateb=&owner=include&count=10&output=atom"
    )
    body = fetch(url)
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise ParseError(f"Could not parse the EDGAR filing index: {exc}") from exc

    node = root.find(f".//{_ANY}accession-number")
    return node.text.strip() if node is not None and node.text else None


def _filing_url(cik: str, accession: str) -> str:
    """The archive path for one filing.

    Addressed by CIK, never by series id: a series is a fund within a
    trust, and the trust's CIK is what /Archives/edgar/data is keyed on.
    Passing the series id here returns 404, and an offline test with a
    stubbed fetcher cannot see that.
    """
    bare = accession.replace("-", "")
    return f"{SEC_HOST}/Archives/edgar/data/{cik}/{bare}/primary_doc.xml"


def fetch_holdings(
    symbol: str, *, fetch=None, cache_dir: Path = CACHE_DIR
) -> FundHoldings:
    """The latest reported holdings for one fund ticker.

    Cached by ``(seriesId, accession)``. A filed report never changes, so a
    cache hit is the same document rather than a stale fallback.
    """
    fetch = fetch or _default_fetch
    cache_dir = Path(cache_dir)

    found = ticker_to_cik_series(symbol, fetch=fetch, cache_dir=cache_dir)
    if found is None:
        raise InvestbotError(
            f"{symbol} is not listed in the SEC fund ticker index, so its "
            "holdings cannot be resolved."
        )
    cik, series_id = found

    accession = _latest_accession(series_id, fetch=fetch)
    if accession is None:
        raise InvestbotError(f"No N-PORT filing found for {symbol} ({series_id}).")

    cached = cache_dir / f"{series_id}_{accession}.xml"
    if cached.exists():
        xml_text = cached.read_text()
    else:
        xml_text = fetch(_filing_url(cik, accession))
        cached.write_text(xml_text)

    parsed_series, period, holdings = parse_nport(xml_text)
    return FundHoldings(
        symbol=symbol,
        series_id=parsed_series,
        report_period=period,
        holdings=tuple(holdings),
    )
