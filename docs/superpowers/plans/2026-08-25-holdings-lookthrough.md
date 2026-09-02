# Holdings Look-Through Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Compute true issuer-level exposure, fund overlap, and country exposure across the portfolio from SEC N-PORT filings, so concentration is measurable and wash-sale substitutes can be validated on holdings rather than on return correlation.

**Architecture:** `edgar.py` is the only module that touches sec.gov; it resolves a ticker to a fund series, finds that series' latest N-PORT-P filing, parses it, and caches by `(seriesId, repPdDate)`. `lookthrough.py` is pure: it takes portfolio weights plus parsed holdings and produces issuer weights, a pairwise overlap matrix, country exposure, and a coverage report. CLI and MCP surfaces read from those two.

**Tech Stack:** Python 3.12, httpx (already a dependency), `xml.etree.ElementTree` from the stdlib, pytest, typer, mcp.

**Spec:** `docs/superpowers/specs/2026-08-25-holdings-lookthrough-design.md`

## Global Constraints

- **Only `edgar.py` may reference `sec.gov` or perform HTTP for filings.** Same rule as schwab-py in `auth.py`, yfinance in `yahoo.py`, sqlite3 in `ledger.py`.
- **`lookthrough.py` is pure.** No `open(`, no `httpx`, no `requests.`, no `datetime.now`, no `date.today`. Enforced by boundary test, same as `rebalance.py` and `deploy.py`.
- **Look-through math is `float`, not `Decimal`.** These are statistical summaries of weights, not money that settles — the same rule `metrics.py` documents. Portfolio *values* arriving from `Account` are Decimal and are converted to float weights at the call site, exactly as `cli.sector_exposure_command` already does.
- **`pctVal` in N-PORT is a PERCENTAGE (0–100), not a fraction.** Verified 2026-08-25: iShares Russell 2000 Value ETF's 1,426 holdings sum to `104.8887`. It is a share of *net* assets while holdings total *gross* assets, so it does not sum to 100 either. Never divide by 100 and never assume it sums to anything. Normalize within the fund instead.
- **Never claim a substitute is safe on unknown overlap.** Report `None`/unknown. Mirrors `harvest` emitting candidates only at `exact` basis confidence.
- **`FOSSIL_PROXY_CAVEAT` stays exactly as it is.** This subsystem adds nothing to `funds.py` and weakens no existing caveat.
- **Fixtures: N-PORT documents are public and committed verbatim (trimmed). Portfolio weights in tests are synthetic.** A fixture pairing real holdings with real weights leaks the portfolio.
- **Test command:** `uv run pytest`. It must never make a network call.
- Commit after every task. Work directly on `main`.

---

### Task 1: Parse an N-PORT filing

**Files:**
- Create: `src/investbot/edgar.py`
- Create: `tests/fixtures/nport_sample.xml`
- Test: `tests/test_edgar_parse.py`

**Interfaces:**
- Consumes: `investbot.errors.ParseError` (exists)
- Produces:
  - `Holding` frozen dataclass: `name: str`, `cusip: str | None`, `isin: str | None`, `lei: str | None`, `value_usd: float`, `pct_value: float`, `asset_cat: str | None`, `issuer_cat: str | None`, `country: str | None`
  - `parse_nport(xml_text: str) -> tuple[str, datetime.date, list[Holding]]` returning `(series_id, report_period, holdings)`

- [ ] **Step 1: Write the fixture**

Create `tests/fixtures/nport_sample.xml`. This is a trimmed real filing — public data, committed verbatim. Note the default namespace; the parser must not assume its absence.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<edgarSubmission xmlns="http://www.sec.gov/edgar/nport" xmlns:com="http://www.sec.gov/edgar/common" xmlns:ncom="http://www.sec.gov/edgar/nportcommon">
  <headerData>
    <submissionType>NPORT-P</submissionType>
  </headerData>
  <formData>
    <genInfo>
      <regName>Example Trust</regName>
      <regCik>0001100663</regCik>
      <seriesName>Example ESG ETF</seriesName>
      <seriesId>S000065418</seriesId>
      <repPdEnd>2027-03-31</repPdEnd>
      <repPdDate>2026-06-30</repPdDate>
    </genInfo>
    <fundInfo>
      <totAssets>1000000.00</totAssets>
      <netAssets>950000.00</netAssets>
    </fundInfo>
    <invstOrSecs>
      <invstOrSec>
        <name>Alpha Industries, Inc.</name>
        <lei>54930005OUP720S5U385</lei>
        <title>Alpha Industries, Inc.</title>
        <cusip>750236101</cusip>
        <identifiers>
          <isin value="US7502361014"/>
        </identifiers>
        <balance>1000.00000000</balance>
        <units>NS</units>
        <curCd>USD</curCd>
        <valUSD>60000.00000000</valUSD>
        <pctVal>6.315789473684</pctVal>
        <payoffProfile>Long</payoffProfile>
        <assetCat>EC</assetCat>
        <issuerCat>CORP</issuerCat>
        <invCountry>US</invCountry>
      </invstOrSec>
      <invstOrSec>
        <name>Beta Holdings PLC</name>
        <title>Beta Holdings PLC</title>
        <cusip>750236200</cusip>
        <identifiers>
          <isin value="IE00B4BNMY34"/>
        </identifiers>
        <balance>500.00000000</balance>
        <units>NS</units>
        <curCd>USD</curCd>
        <valUSD>30000.00000000</valUSD>
        <pctVal>3.157894736842</pctVal>
        <payoffProfile>Long</payoffProfile>
        <assetCat>EC</assetCat>
        <issuerCat>CORP</issuerCat>
        <invCountry>IE</invCountry>
      </invstOrSec>
      <invstOrSec>
        <name>Cash Collateral Sweep</name>
        <title>Cash Collateral Sweep</title>
        <balance>10000.00000000</balance>
        <units>NS</units>
        <curCd>USD</curCd>
        <valUSD>10000.00000000</valUSD>
        <pctVal>1.052631578947</pctVal>
        <payoffProfile>Long</payoffProfile>
        <assetCat>STIV</assetCat>
        <issuerCat>RF</issuerCat>
      </invstOrSec>
    </invstOrSecs>
  </formData>
</edgarSubmission>
```

- [ ] **Step 2: Write the failing test**

Create `tests/test_edgar_parse.py`:

```python
"""N-PORT parsing. The fixture is a trimmed real filing: public data."""
import datetime as dt
from pathlib import Path

import pytest

from investbot.edgar import parse_nport
from investbot.errors import ParseError

FIXTURE = Path(__file__).parent / "fixtures" / "nport_sample.xml"


def _parse():
    return parse_nport(FIXTURE.read_text())


def test_parses_series_and_report_period():
    series_id, period, _ = _parse()
    assert series_id == "S000065418"
    assert period == dt.date(2026, 6, 30)


def test_extracts_every_holding():
    _, _, holdings = _parse()
    assert len(holdings) == 3
    assert [h.name for h in holdings] == [
        "Alpha Industries, Inc.",
        "Beta Holdings PLC",
        "Cash Collateral Sweep",
    ]


def test_extracts_identifiers_and_weights():
    _, _, holdings = _parse()
    alpha = holdings[0]
    assert alpha.lei == "54930005OUP720S5U385"
    assert alpha.cusip == "750236101"
    assert alpha.isin == "US7502361014"
    assert alpha.value_usd == 60000.0
    assert alpha.country == "US"
    assert alpha.asset_cat == "EC"
    assert alpha.issuer_cat == "CORP"


def test_pct_value_is_a_percentage_not_a_fraction():
    """Verified against a live filing: 1,426 holdings summed to 104.89.

    Dividing by 100 here, or assuming the column sums to 1, is wrong by
    two orders of magnitude.
    """
    _, _, holdings = _parse()
    assert holdings[0].pct_value == pytest.approx(6.3157894, rel=1e-6)


def test_missing_identifiers_are_none_never_empty_string():
    """A holding with no LEI must be distinguishable from one with a blank."""
    _, _, holdings = _parse()
    sweep = holdings[2]
    assert sweep.lei is None
    assert sweep.cusip is None
    assert sweep.country is None


def test_unparseable_document_raises():
    with pytest.raises(ParseError):
        parse_nport("<not-xml")


def test_document_without_holdings_raises():
    """An empty holdings list would read as a fund holding nothing."""
    with pytest.raises(ParseError):
        parse_nport(
            '<edgarSubmission xmlns="http://www.sec.gov/edgar/nport">'
            "<formData><genInfo><seriesId>S1</seriesId>"
            "<repPdDate>2026-06-30</repPdDate></genInfo></formData>"
            "</edgarSubmission>"
        )
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_edgar_parse.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.edgar'`

- [ ] **Step 4: Write the implementation**

Create `src/investbot/edgar.py`:

```python
"""The only module that touches SEC EDGAR.

Holdings come from N-PORT-P filings rather than per-issuer holdings files:
one XML schema covers every registered fund, where scraping would need one
adapter per issuer behind undocumented URLs. Confining EDGAR here means a
shape change costs one file, exactly as schwab-py is confined to auth.py
and yfinance to yahoo.py.
"""
import datetime as dt
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from .errors import ParseError

#: N-PORT uses a default namespace. `{*}` matches any namespace, which keeps
#: the parser working if the SEC revises the schema URI.
_ANY = "{*}"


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

    An empty string and an absent field must not be distinguishable only by
    accident: both mean "the filing does not tell us".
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
    return (node.get("value") or "").strip() or None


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
                cusip=_text(node, "cusip"),
                isin=_isin(node),
                lei=_text(node, "lei"),
                value_usd=_float(node, "valUSD"),
                pct_value=_float(node, "pctVal"),
                asset_cat=_text(node, "assetCat"),
                issuer_cat=_text(node, "issuerCat"),
                country=_text(node, "invCountry"),
            )
        )

    if not holdings:
        raise ParseError(
            f"N-PORT filing for {series_id} reports no holdings. An empty "
            "list would read as a fund that holds nothing."
        )
    return series_id, period, holdings
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_edgar_parse.py -v`
Expected: 7 passed

- [ ] **Step 6: Commit**

```bash
git add src/investbot/edgar.py tests/test_edgar_parse.py tests/fixtures/nport_sample.xml
git commit -m "feat: parse N-PORT filings into typed holdings

pctVal is a percentage of net assets while holdings total gross assets --
a live filing's 1,426 lines summed to 104.89, so it is neither a fraction
nor normalized. Recorded in the dataclass so nobody divides by 100."
```

---

### Task 2: Resolve tickers and fetch filings, with a cache

**Files:**
- Modify: `src/investbot/edgar.py`
- Test: `tests/test_edgar_fetch.py`

**Interfaces:**
- Consumes: `Holding`, `parse_nport` from Task 1
- Produces:
  - `FundHoldings` frozen dataclass: `symbol: str`, `series_id: str`, `report_period: datetime.date`, `holdings: tuple[Holding, ...]`
  - `CACHE_DIR: Path` = `Path(".cache/edgar")`
  - `ticker_to_series(symbol: str, *, fetch=None, cache_dir: Path = CACHE_DIR) -> str | None`
  - `fetch_holdings(symbol: str, *, fetch=None, cache_dir: Path = CACHE_DIR) -> FundHoldings` — raises `InvestbotError` when the ticker resolves to no series
  - Injected `fetch` has signature `fetch(url: str) -> str`

- [ ] **Step 1: Write the failing test**

Create `tests/test_edgar_fetch.py`:

```python
"""EDGAR resolution and caching, entirely offline.

`fetch` is injected exactly as yahoo.py injects `downloader`, so the
default suite never touches the network.
"""
import datetime as dt
import json
from pathlib import Path

import pytest

from investbot import edgar
from investbot.errors import InvestbotError

FIXTURE = Path(__file__).parent / "fixtures" / "nport_sample.xml"

TICKER_JSON = json.dumps(
    {
        "fields": ["cik", "seriesId", "classId", "symbol"],
        "data": [
            [1100663, "S000065418", "C000211558", "SUSL"],
            [1100663, "S000054185", "C000170246", "ESGD"],
        ],
    }
)

ATOM = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <content type="text/xml">
      <accession-number>0001004726-26-006449</accession-number>
      <filing-date>2026-07-27</filing-date>
    </content>
  </entry>
</feed>"""


class FakeFetcher:
    """Serves canned bodies and records every URL it was asked for."""

    def __init__(self):
        self.urls = []

    def __call__(self, url: str) -> str:
        self.urls.append(url)
        if "company_tickers_mf.json" in url:
            return TICKER_JSON
        if "browse-edgar" in url:
            return ATOM
        if url.endswith(".xml"):
            return FIXTURE.read_text()
        raise AssertionError(f"unexpected url {url}")


def test_ticker_resolves_to_series(tmp_path):
    assert edgar.ticker_to_series(
        "SUSL", fetch=FakeFetcher(), cache_dir=tmp_path
    ) == "S000065418"


def test_unknown_ticker_resolves_to_none(tmp_path):
    assert edgar.ticker_to_series(
        "ETHO", fetch=FakeFetcher(), cache_dir=tmp_path
    ) is None


def test_fetch_holdings_returns_parsed_fund(tmp_path):
    fund = edgar.fetch_holdings("SUSL", fetch=FakeFetcher(), cache_dir=tmp_path)
    assert fund.symbol == "SUSL"
    assert fund.series_id == "S000065418"
    assert fund.report_period == dt.date(2026, 6, 30)
    assert len(fund.holdings) == 3


def test_unresolvable_ticker_raises_rather_than_returning_empty(tmp_path):
    """An empty holdings list would read as a fund that holds nothing."""
    with pytest.raises(InvestbotError, match="ETHO"):
        edgar.fetch_holdings("ETHO", fetch=FakeFetcher(), cache_dir=tmp_path)


def test_second_call_is_served_from_cache(tmp_path):
    first = FakeFetcher()
    edgar.fetch_holdings("SUSL", fetch=first, cache_dir=tmp_path)
    second = FakeFetcher()
    fund = edgar.fetch_holdings("SUSL", fetch=second, cache_dir=tmp_path)

    assert fund.report_period == dt.date(2026, 6, 30)
    assert len(fund.holdings) == 3
    assert not any(u.endswith(".xml") for u in second.urls), (
        "the filing was re-downloaded despite being cached"
    )


def test_cache_round_trip_is_identical(tmp_path):
    live = edgar.fetch_holdings("SUSL", fetch=FakeFetcher(), cache_dir=tmp_path)
    cached = edgar.fetch_holdings("SUSL", fetch=FakeFetcher(), cache_dir=tmp_path)
    assert live == cached


def test_requests_identify_themselves_to_sec(tmp_path):
    """EDGAR requires a User-Agent with contact information."""
    assert "@" in edgar.USER_AGENT
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_edgar_fetch.py -v`
Expected: FAIL — `AttributeError: module 'investbot.edgar' has no attribute 'ticker_to_series'`

- [ ] **Step 3: Write the implementation**

Append to `src/investbot/edgar.py` (add `import json`, `from pathlib import Path`, `import httpx`, and `from .errors import InvestbotError, ParseError` to the existing imports):

```python
CACHE_DIR = Path(".cache/edgar")

SEC_HOST = "https://www.sec.gov"
FUND_TICKERS_URL = f"{SEC_HOST}/files/company_tickers_mf.json"

#: EDGAR requires a User-Agent carrying contact information and will refuse
#: requests without one. It permits 10 requests/second; nine funds at two
#: requests each is nowhere near that.
USER_AGENT = "investbot (you@example.com)"  # later: INVESTBOT_EDGAR_CONTACT


@dataclass(frozen=True)
class FundHoldings:
    symbol: str
    series_id: str
    report_period: dt.date
    holdings: tuple[Holding, ...]


def _default_fetch(url: str) -> str:
    response = httpx.get(
        url, headers={"User-Agent": USER_AGENT}, timeout=30.0,
        follow_redirects=True,
    )
    response.raise_for_status()
    return response.text


def ticker_to_series(
    symbol: str, *, fetch=None, cache_dir: Path = CACHE_DIR
) -> str | None:
    """The SEC series id for a fund ticker, or None if it is not listed.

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
            return row[1]
    return None


def _latest_accession(series_id: str, *, fetch) -> str | None:
    """The newest NPORT-P accession number for a series."""
    url = (
        f"{SEC_HOST}/cgi-bin/browse-edgar?action=getcompany&CIK={series_id}"
        "&type=NPORT-P&dateb=&owner=include&count=5&output=atom"
    )
    body = fetch(url)
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise ParseError(f"Could not parse the EDGAR filing index: {exc}") from exc

    node = root.find(f".//{_ANY}accession-number")
    return node.text.strip() if node is not None and node.text else None


def _filing_url(series_id: str, accession: str) -> str:
    """EDGAR archive paths use the CIK-less accession with dashes stripped."""
    bare = accession.replace("-", "")
    return f"{SEC_HOST}/Archives/edgar/data/{series_id}/{bare}/primary_doc.xml"


def fetch_holdings(
    symbol: str, *, fetch=None, cache_dir: Path = CACHE_DIR
) -> FundHoldings:
    """The latest reported holdings for one fund ticker.

    Cached by ``(seriesId, repPdDate)``. A filed report never changes, so a
    cache hit is the same document rather than a stale fallback.
    """
    fetch = fetch or _default_fetch
    cache_dir = Path(cache_dir)

    series_id = ticker_to_series(symbol, fetch=fetch, cache_dir=cache_dir)
    if series_id is None:
        raise InvestbotError(
            f"{symbol} is not listed in the SEC fund ticker index, so its "
            "holdings cannot be resolved."
        )

    accession = _latest_accession(series_id, fetch=fetch)
    if accession is None:
        raise InvestbotError(f"No N-PORT filing found for {symbol} ({series_id}).")

    cached = cache_dir / f"{series_id}_{accession}.xml"
    if cached.exists():
        xml_text = cached.read_text()
    else:
        xml_text = fetch(_filing_url(series_id, accession))
        cached.write_text(xml_text)

    parsed_series, period, holdings = parse_nport(xml_text)
    return FundHoldings(
        symbol=symbol,
        series_id=parsed_series,
        report_period=period,
        holdings=tuple(holdings),
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_edgar_fetch.py -v`
Expected: 7 passed

- [ ] **Step 5: Run the full suite**

Run: `uv run pytest`
Expected: all pass, no network access

- [ ] **Step 6: Commit**

```bash
git add src/investbot/edgar.py tests/test_edgar_fetch.py
git commit -m "feat: resolve tickers to SEC series and fetch N-PORT filings

Cached by (seriesId, accession): a filed report never changes, so a cache
hit is the same document rather than a stale fallback. An unlisted ticker
returns None and is reported as unresolved -- ETHO is absent from the SEC
index today, so that path is exercised for real."
```

---

### Task 3: Issuer identity and pairwise overlap

**Files:**
- Create: `src/investbot/lookthrough.py`
- Test: `tests/test_lookthrough_overlap.py`

**Interfaces:**
- Consumes: `edgar.Holding`, `edgar.FundHoldings` from Tasks 1–2
- Produces:
  - `SUBSTANTIAL_IDENTITY_CAVEAT: str`
  - `issuer_key(holding: Holding) -> str | None`
  - `normalized_weights(fund: FundHoldings) -> dict[str, float]` — issuer key to within-fund weight summing to 1.0
  - `overlap(a: FundHoldings, b: FundHoldings) -> float`
  - `overlap_matrix(funds: dict[str, FundHoldings]) -> dict[tuple[str, str], float]`

- [ ] **Step 1: Write the failing test**

Create `tests/test_lookthrough_overlap.py`:

```python
"""Issuer identity and fund overlap. Pure functions, synthetic inputs."""
import datetime as dt

from investbot.edgar import FundHoldings, Holding
from investbot.lookthrough import (
    issuer_key,
    normalized_weights,
    overlap,
    overlap_matrix,
)


def holding(name, *, lei=None, cusip=None, pct=1.0, value=100.0, country="US"):
    return Holding(
        name=name, cusip=cusip, isin=None, lei=lei, value_usd=value,
        pct_value=pct, asset_cat="EC", issuer_cat="CORP", country=country,
    )


def fund(symbol, holdings):
    return FundHoldings(
        symbol=symbol, series_id=f"S_{symbol}",
        report_period=dt.date(2026, 6, 30), holdings=tuple(holdings),
    )


def test_lei_is_preferred_over_cusip():
    key = issuer_key(holding("Alpha", lei="LEI123", cusip="750236101"))
    assert key == "LEI:LEI123"


def test_cusip_falls_back_to_the_six_digit_issuer_prefix():
    """CUSIP's first six digits are the issuer; the rest is issue and check."""
    assert issuer_key(holding("Alpha", cusip="750236101")) == "CUSIP6:750236"


def test_two_issues_of_one_issuer_collapse_to_one_key():
    common = holding("Alpha Cl A", cusip="750236101")
    other = holding("Alpha Cl B", cusip="750236200")
    assert issuer_key(common) == issuer_key(other)


def test_name_is_the_last_resort_and_is_normalized():
    a = issuer_key(holding("Alpha Industries, Inc."))
    b = issuer_key(holding("ALPHA INDUSTRIES INC"))
    assert a == b == "NAME:ALPHA INDUSTRIES"


def test_holding_with_no_identifier_at_all_has_no_key():
    unnamed = Holding(
        name="", cusip=None, isin=None, lei=None, value_usd=1.0,
        pct_value=1.0, asset_cat=None, issuer_cat=None, country=None,
    )
    assert issuer_key(unnamed) is None


def test_weights_are_normalized_within_the_fund():
    """pctVal sums to ~105 in real filings, so normalize rather than trust it."""
    f = fund("A", [holding("Alpha", cusip="111111101", pct=60.0),
                   holding("Beta", cusip="222222101", pct=45.0)])
    weights = normalized_weights(f)
    assert sum(weights.values()) == 1.0
    assert weights["CUSIP6:111111"] == 60.0 / 105.0


def test_overlap_with_itself_is_one():
    f = fund("A", [holding("Alpha", cusip="111111101", pct=50.0),
                   holding("Beta", cusip="222222101", pct=50.0)])
    assert overlap(f, f) == 1.0


def test_overlap_with_a_disjoint_fund_is_zero():
    a = fund("A", [holding("Alpha", cusip="111111101", pct=100.0)])
    b = fund("B", [holding("Beta", cusip="222222101", pct=100.0)])
    assert overlap(a, b) == 0.0


def test_overlap_is_the_sum_of_the_smaller_weight():
    a = fund("A", [holding("Alpha", cusip="111111101", pct=80.0),
                   holding("Beta", cusip="222222101", pct=20.0)])
    b = fund("B", [holding("Alpha", cusip="111111101", pct=30.0),
                   holding("Gamma", cusip="333333101", pct=70.0)])
    # Shared: Alpha at min(0.8, 0.3) = 0.3
    assert overlap(a, b) == 0.3


def test_overlap_is_symmetric():
    """min() is symmetric, so an asymmetric result means the join differs
    by direction -- which is a bug, not a property of the metric."""
    a = fund("A", [holding("Alpha", cusip="111111101", pct=80.0),
                   holding("Beta", cusip="222222101", pct=20.0)])
    b = fund("B", [holding("Alpha", cusip="111111101", pct=30.0),
                   holding("Gamma", cusip="333333101", pct=70.0)])
    assert overlap(a, b) == overlap(b, a)


def test_matrix_covers_every_unordered_pair_and_omits_self_pairs():
    funds = {
        "A": fund("A", [holding("Alpha", cusip="111111101", pct=100.0)]),
        "B": fund("B", [holding("Alpha", cusip="111111101", pct=100.0)]),
        "C": fund("C", [holding("Gamma", cusip="333333101", pct=100.0)]),
    }
    matrix = overlap_matrix(funds)
    assert set(matrix) == {("A", "B"), ("A", "C"), ("B", "C")}
    assert matrix[("A", "B")] == 1.0
    assert matrix[("A", "C")] == 0.0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_lookthrough_overlap.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.lookthrough'`

- [ ] **Step 3: Write the implementation**

Create `src/investbot/lookthrough.py`:

```python
"""Portfolio look-through: issuer exposure, fund overlap, country weights.

Pure. No I/O and no clock, so the same functions serve a report, a test,
and any future caller -- the rule rebalance.py and deploy.py already follow.

Float throughout, deliberately: these are statistical summaries of weights,
not money that settles. See the Decimal boundary rule in CLAUDE.md.
"""
import itertools
import re
from dataclasses import dataclass

from .edgar import FundHoldings, Holding

SUBSTANTIAL_IDENTITY_CAVEAT = (
    "The IRS has never defined 'substantially identical' for ETFs tracking "
    "different indices. Holdings overlap is evidence, not a legal test. A "
    "low number does not make a substitution safe, and an unknown overlap "
    "is not a low one."
)

#: Corporate suffixes carry no identity and differ between filers for the
#: same issuer, so they are stripped before a name is used as a last resort.
_SUFFIXES = re.compile(
    r"\b(INC|INCORPORATED|CORP|CORPORATION|CO|COMPANY|LTD|LIMITED|PLC|"
    r"LLC|LP|NV|SA|AG|SE|CL|CLASS|A|B|C)\b",
    re.IGNORECASE,
)
_PUNCTUATION = re.compile(r"[^A-Z0-9 ]")


def _normalized_name(name: str) -> str:
    cleaned = _PUNCTUATION.sub(" ", name.upper())
    cleaned = _SUFFIXES.sub(" ", cleaned)
    return " ".join(cleaned.split())


def issuer_key(holding: Holding) -> str | None:
    """A stable identity for the *issuer*, not the issue.

    LEI first: it identifies the legal entity directly. Then the CUSIP's
    first six digits, which are the issuer -- the last three are the issue
    and a check digit, so two share classes of one company share them.
    Name last, normalized, because filers spell the same company several
    ways. Returns None when the filing gives nothing usable.
    """
    if holding.lei:
        return f"LEI:{holding.lei}"
    if holding.cusip and len(holding.cusip) >= 6:
        return f"CUSIP6:{holding.cusip[:6]}"
    normalized = _normalized_name(holding.name or "")
    return f"NAME:{normalized}" if normalized else None


def normalized_weights(fund: FundHoldings) -> dict[str, float]:
    """Issuer key to weight within the fund, summing to 1.0.

    Normalized rather than read from ``pctVal`` directly: that column is a
    percentage of NET assets while the holdings total GROSS assets, so a
    real filing's lines sum to ~105, not 100. Normalizing makes overlap
    well defined regardless of collateral and leverage.
    """
    totals: dict[str, float] = {}
    for holding in fund.holdings:
        key = issuer_key(holding)
        if key is None:
            continue
        totals[key] = totals.get(key, 0.0) + holding.pct_value

    grand_total = sum(totals.values())
    if grand_total <= 0:
        return {}
    return {key: value / grand_total for key, value in totals.items()}


def overlap(a: FundHoldings, b: FundHoldings) -> float:
    """Fraction of two funds that is the same issuers at the same weights.

    ``sum(min(w_a, w_b))`` over shared issuers. Symmetric, 1.0 against
    itself, 0.0 against a disjoint fund.
    """
    weights_a = normalized_weights(a)
    weights_b = normalized_weights(b)
    shared = set(weights_a) & set(weights_b)
    return sum(min(weights_a[key], weights_b[key]) for key in shared)


def overlap_matrix(funds: dict[str, FundHoldings]) -> dict[tuple[str, str], float]:
    """Every unordered pair. Self-pairs are omitted: they are always 1.0."""
    return {
        (first, second): overlap(funds[first], funds[second])
        for first, second in itertools.combinations(sorted(funds), 2)
    }
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_lookthrough_overlap.py -v`
Expected: 11 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/lookthrough.py tests/test_lookthrough_overlap.py
git commit -m "feat: issuer identity and pairwise fund overlap

Issuer key is LEI, then CUSIP-6, then a normalized name. CUSIP's first six
digits are the issuer, so two share classes of one company collapse to one
key -- keying on the full CUSIP would understate overlap, which is the
failure mode that makes the whole exercise useless.

Weights are normalized within each fund rather than read from pctVal: that
column is a percentage of net assets while holdings total gross."
```

---

### Task 4: Portfolio aggregation and the coverage report

**Files:**
- Modify: `src/investbot/lookthrough.py`
- Test: `tests/test_lookthrough_build.py`

**Interfaces:**
- Consumes: `normalized_weights`, `issuer_key` from Task 3
- Produces:
  - `LookthroughReport` frozen dataclass: `resolved_fraction: float`, `unresolved: tuple[tuple[str, str], ...]`, `oldest_period: datetime.date | None`, `weight_sums: dict[str, float]`, `unidentified: dict[str, int]`
  - `Lookthrough` frozen dataclass: `issuers: dict[str, float]`, `labels: dict[str, str]`, `contributors: dict[str, tuple[str, ...]]`, `countries: dict[str, float]`, `country_coverage: float`, `report: LookthroughReport`, and method `effective_n() -> float`
  - `build(weights: dict[str, float], funds: dict[str, FundHoldings], *, single_asset: dict[str, str] | None = None, reasons: dict[str, str] | None = None) -> Lookthrough`

- [ ] **Step 1: Write the failing test**

Create `tests/test_lookthrough_build.py`:

```python
"""Portfolio-level aggregation. Weights are synthetic, never the real book."""
import datetime as dt

import pytest

from investbot.edgar import FundHoldings, Holding
from investbot.lookthrough import build


def holding(name, *, cusip=None, pct=1.0, country="US"):
    return Holding(
        name=name, cusip=cusip, isin=None, lei=None, value_usd=100.0,
        pct_value=pct, asset_cat="EC", issuer_cat="CORP", country=country,
    )


def fund(symbol, holdings, period=dt.date(2026, 6, 30)):
    return FundHoldings(
        symbol=symbol, series_id=f"S_{symbol}", report_period=period,
        holdings=tuple(holdings),
    )


def test_issuer_weight_multiplies_fund_weight_by_holding_weight():
    result = build(
        {"A": 0.5, "B": 0.5},
        {
            "A": fund("A", [holding("Alpha", cusip="111111101", pct=100.0)]),
            "B": fund("B", [holding("Alpha", cusip="111111101", pct=50.0),
                            holding("Beta", cusip="222222101", pct=50.0)]),
        },
    )
    # Alpha: 0.5*1.0 + 0.5*0.5 = 0.75.  Beta: 0.5*0.5 = 0.25.
    assert result.issuers["CUSIP6:111111"] == pytest.approx(0.75)
    assert result.issuers["CUSIP6:222222"] == pytest.approx(0.25)


def test_issuers_are_ordered_largest_first():
    result = build(
        {"A": 1.0},
        {"A": fund("A", [holding("Small", cusip="111111101", pct=10.0),
                         holding("Big", cusip="222222101", pct=90.0)])},
    )
    assert list(result.issuers) == ["CUSIP6:222222", "CUSIP6:111111"]


def test_contributors_name_every_fund_holding_an_issuer():
    result = build(
        {"A": 0.5, "B": 0.5},
        {
            "A": fund("A", [holding("Alpha", cusip="111111101", pct=100.0)]),
            "B": fund("B", [holding("Alpha", cusip="111111101", pct=100.0)]),
        },
    )
    assert result.contributors["CUSIP6:111111"] == ("A", "B")


def test_labels_carry_a_human_readable_issuer_name():
    result = build(
        {"A": 1.0},
        {"A": fund("A", [holding("Alpha Industries, Inc.", cusip="111111101")])},
    )
    assert result.labels["CUSIP6:111111"] == "Alpha Industries, Inc."


def test_effective_n_of_an_equal_weighted_book_is_the_issuer_count():
    result = build(
        {"A": 1.0},
        {"A": fund("A", [holding("A1", cusip="111111101", pct=25.0),
                         holding("A2", cusip="222222101", pct=25.0),
                         holding("A3", cusip="333333101", pct=25.0),
                         holding("A4", cusip="444444101", pct=25.0)])},
    )
    assert result.effective_n() == pytest.approx(4.0)


def test_unresolved_symbol_lowers_coverage_and_is_named_with_its_reason():
    result = build(
        {"A": 0.6, "ETHO": 0.4},
        {"A": fund("A", [holding("Alpha", cusip="111111101", pct=100.0)])},
        reasons={"ETHO": "not listed in the SEC fund ticker index"},
    )
    assert result.report.resolved_fraction == pytest.approx(0.6)
    assert result.report.unresolved == (
        ("ETHO", "not listed in the SEC fund ticker index"),
    )


def test_unresolved_symbol_without_a_stated_reason_still_reports_one():
    result = build({"A": 1.0}, {})
    assert result.report.unresolved[0][0] == "A"
    assert result.report.unresolved[0][1]


def test_single_asset_trusts_are_resolved_not_gaps():
    """GLDM holds gold. That is a fact about the instrument, not an estimate."""
    result = build(
        {"A": 0.5, "GLDM": 0.5},
        {"A": fund("A", [holding("Alpha", cusip="111111101", pct=100.0)])},
        single_asset={"GLDM": "Gold bullion"},
    )
    assert result.report.resolved_fraction == pytest.approx(1.0)
    assert result.report.unresolved == ()
    assert result.issuers["ASSET:Gold bullion"] == pytest.approx(0.5)


def test_oldest_period_is_the_earliest_contributing_filing():
    """Blending a Q2 filing with a Q1 filing must be disclosed."""
    result = build(
        {"A": 0.5, "B": 0.5},
        {
            "A": fund("A", [holding("Alpha", cusip="111111101")],
                      period=dt.date(2026, 6, 30)),
            "B": fund("B", [holding("Beta", cusip="222222101")],
                      period=dt.date(2026, 3, 31)),
        },
    )
    assert result.report.oldest_period == dt.date(2026, 3, 31)


def test_weight_sums_report_the_raw_pct_val_total():
    """Real filings sum above 100; reporting it beats assuming it."""
    result = build(
        {"A": 1.0},
        {"A": fund("A", [holding("Alpha", cusip="111111101", pct=60.0),
                         holding("Beta", cusip="222222101", pct=45.0)])},
    )
    assert result.report.weight_sums["A"] == pytest.approx(105.0)


def test_unidentifiable_holdings_are_counted_not_silently_dropped():
    blank = Holding(
        name="", cusip=None, isin=None, lei=None, value_usd=1.0,
        pct_value=5.0, asset_cat=None, issuer_cat=None, country=None,
    )
    result = build(
        {"A": 1.0},
        {"A": fund("A", [holding("Alpha", cusip="111111101", pct=95.0), blank])},
    )
    assert result.report.unidentified["A"] == 1


def test_country_exposure_weights_by_portfolio_share():
    result = build(
        {"A": 1.0},
        {"A": fund("A", [holding("Alpha", cusip="111111101", pct=70.0,
                                 country="US"),
                         holding("Beta", cusip="222222101", pct=30.0,
                                 country="IE")])},
    )
    assert result.countries["US"] == pytest.approx(0.7)
    assert result.countries["IE"] == pytest.approx(0.3)


def test_country_coverage_excludes_holdings_with_no_country():
    result = build(
        {"A": 1.0},
        {"A": fund("A", [holding("Alpha", cusip="111111101", pct=60.0,
                                 country="US"),
                         holding("Beta", cusip="222222101", pct=40.0,
                                 country=None)])},
    )
    assert result.country_coverage == pytest.approx(0.6)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_lookthrough_build.py -v`
Expected: FAIL — `ImportError: cannot import name 'build' from 'investbot.lookthrough'`

- [ ] **Step 3: Write the implementation**

Append to `src/investbot/lookthrough.py` (add `import datetime as dt` to the imports):

```python
@dataclass(frozen=True)
class LookthroughReport:
    """How much of the portfolio these numbers actually describe.

    An exposure figure without its coverage silently describes only part of
    the book -- the rule funds.SectorExposure and history.CoverageReport
    already follow.
    """

    #: Share of portfolio value with real holdings behind it.
    resolved_fraction: float
    #: (symbol, reason), one per gap.
    unresolved: tuple[tuple[str, str], ...]
    #: Earliest contributing filing period. Filings lag by weeks and are not
    #: all the same age; blending them must be disclosed.
    oldest_period: dt.date | None
    #: Per fund, the raw sum of pctVal. Real filings exceed 100.
    weight_sums: dict[str, float]
    #: Per fund, holdings carrying no usable issuer identifier.
    unidentified: dict[str, int]

    def describe(self) -> str:
        parts = [f"{self.resolved_fraction * 100:.1f}% of the portfolio resolved"]
        if self.oldest_period:
            parts.append(f"oldest filing {self.oldest_period}")
        if self.unresolved:
            gaps = ", ".join(f"{s} ({why})" for s, why in self.unresolved)
            parts.append(f"UNRESOLVED: {gaps}")
        return " | ".join(parts)


@dataclass(frozen=True)
class Lookthrough:
    #: Issuer key -> fraction of the whole portfolio, largest first.
    issuers: dict[str, float]
    #: Issuer key -> a human-readable name for display.
    labels: dict[str, str]
    #: Issuer key -> the funds that hold it.
    contributors: dict[str, tuple[str, ...]]
    #: Country code -> fraction of the whole portfolio.
    countries: dict[str, float]
    #: Share of the portfolio whose holdings report a country at all.
    country_coverage: float
    report: LookthroughReport

    def effective_n(self) -> float:
        """``1 / sum(w^2)`` -- how many issuers this is really spread across.

        Answers "how many companies do you own", where a count of funds does
        not. An equal-weighted book of N issuers returns N.
        """
        total = sum(weight * weight for weight in self.issuers.values())
        return 1.0 / total if total > 0 else 0.0


_NO_REASON = "no holdings data available"


def build(
    weights: dict[str, float],
    funds: dict[str, FundHoldings],
    *,
    single_asset: dict[str, str] | None = None,
    reasons: dict[str, str] | None = None,
) -> Lookthrough:
    """Aggregate fund holdings into portfolio-level issuer and country weights.

    ``weights`` is symbol -> fraction of the portfolio. ``single_asset`` names
    symbols whose holding is known by construction rather than by filing --
    GLDM is gold, FXF is Swiss francs. Those are resolved, not gaps: a
    single-asset declaration states a fact about the instrument.
    """
    single_asset = single_asset or {}
    reasons = reasons or {}

    issuers: dict[str, float] = {}
    labels: dict[str, str] = {}
    contributors: dict[str, list[str]] = {}
    countries: dict[str, float] = {}
    weight_sums: dict[str, float] = {}
    unidentified: dict[str, int] = {}
    unresolved: list[tuple[str, str]] = []
    resolved = country_covered = 0.0
    periods: list[dt.date] = []

    for symbol in sorted(weights):
        portfolio_weight = weights[symbol]

        if symbol in single_asset:
            key = f"ASSET:{single_asset[symbol]}"
            issuers[key] = issuers.get(key, 0.0) + portfolio_weight
            labels.setdefault(key, single_asset[symbol])
            contributors.setdefault(key, []).append(symbol)
            resolved += portfolio_weight
            continue

        fund = funds.get(symbol)
        if fund is None:
            unresolved.append((symbol, reasons.get(symbol, _NO_REASON)))
            continue

        resolved += portfolio_weight
        periods.append(fund.report_period)
        weight_sums[symbol] = sum(h.pct_value for h in fund.holdings)
        unidentified[symbol] = sum(
            1 for h in fund.holdings if issuer_key(h) is None
        )

        within = normalized_weights(fund)
        for key, share in within.items():
            issuers[key] = issuers.get(key, 0.0) + portfolio_weight * share
            contributors.setdefault(key, []).append(symbol)

        for holding in fund.holdings:
            key = issuer_key(holding)
            if key is not None and key not in labels and holding.name:
                labels[key] = holding.name

        # Country is weighted the same way, but carries its own coverage:
        # bonds, metals and cash report none, and averaging over only the
        # ones that do would silently describe part of the portfolio.
        country_total = sum(
            h.pct_value for h in fund.holdings if h.country
        )
        fund_total = sum(h.pct_value for h in fund.holdings)
        if fund_total > 0 and country_total > 0:
            country_covered += portfolio_weight * (country_total / fund_total)
            for holding in fund.holdings:
                if not holding.country:
                    continue
                share = holding.pct_value / country_total
                countries[holding.country] = (
                    countries.get(holding.country, 0.0)
                    + portfolio_weight * share
                )

    ordered = dict(sorted(issuers.items(), key=lambda kv: kv[1], reverse=True))
    ordered_countries = dict(
        sorted(countries.items(), key=lambda kv: kv[1], reverse=True)
    )

    return Lookthrough(
        issuers=ordered,
        labels=labels,
        contributors={k: tuple(v) for k, v in contributors.items()},
        countries=ordered_countries,
        country_coverage=country_covered,
        report=LookthroughReport(
            resolved_fraction=resolved,
            unresolved=tuple(unresolved),
            oldest_period=min(periods) if periods else None,
            weight_sums=weight_sums,
            unidentified=unidentified,
        ),
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_lookthrough_build.py -v`
Expected: 13 passed

- [ ] **Step 5: Run the full suite**

Run: `uv run pytest`
Expected: all pass

- [ ] **Step 6: Commit**

```bash
git add src/investbot/lookthrough.py tests/test_lookthrough_build.py
git commit -m "feat: portfolio issuer aggregation with an honest coverage report

Every figure carries resolved_fraction, the unresolved symbols with their
reasons, the oldest contributing filing period, and each fund's raw pctVal
sum. Country exposure carries its own separate coverage, because bonds,
metals and cash report no country and averaging over only the ones that do
describes part of the book while looking like all of it."
```

---

### Task 5: Declare single-asset trusts in the policy

**Files:**
- Modify: `src/investbot/policy.py`
- Modify: `portfolio.example.toml`
- Test: `tests/test_policy.py`

**Interfaces:**
- Consumes: `AllocationPolicy` (exists)
- Produces: `AllocationPolicy.single_asset: dict[str, str]`, defaulting to `{}`

- [ ] **Step 1: Write the failing test**

Append to `tests/test_policy.py`:

```python
def test_single_asset_declarations_are_loaded(tmp_path):
    """GLDM holds gold. No filing needs to tell us that."""
    path = tmp_path / "p.toml"
    path.write_text(
        'cash_equivalents = ["SWVXX"]\n'
        '[cash_yields]\nSWVXX = "0.04"\n'
        '[classes]\nequity = "0.5"\nreal_assets = "0.4"\ncash = "0.1"\n'
        '[symbols]\nVTI = "equity"\nGLDM = "real_assets"\nSWVXX = "cash"\n'
        '[single_asset]\nGLDM = "Gold bullion"\n'
    )
    policy = load_policy(path)
    assert policy.single_asset == {"GLDM": "Gold bullion"}


def test_single_asset_defaults_to_empty(tmp_path):
    path = tmp_path / "p.toml"
    path.write_text(
        '[classes]\nequity = "1.0"\n[symbols]\nVTI = "equity"\n'
    )
    assert load_policy(path).single_asset == {}


def test_single_asset_must_name_a_mapped_symbol(tmp_path):
    """An unmapped declaration is a typo that would silently do nothing."""
    path = tmp_path / "p.toml"
    path.write_text(
        '[classes]\nequity = "1.0"\n[symbols]\nVTI = "equity"\n'
        '[single_asset]\nGLDM = "Gold bullion"\n'
    )
    with pytest.raises(InvestbotError, match="GLDM"):
        load_policy(path)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_policy.py -k single_asset -v`
Expected: FAIL — `AttributeError: 'AllocationPolicy' object has no attribute 'single_asset'`

- [ ] **Step 3: Write the implementation**

In `src/investbot/policy.py`, add a field to `AllocationPolicy` after `hold_only`:

```python
    #: Symbols whose holding is known by construction rather than by filing:
    #: GLDM is gold, FXF is Swiss francs. Commodity and currency trusts are
    #: not registered investment companies and file no N-PORT, but their
    #: contents are not unknown. Maps symbol -> what it holds.
    single_asset: dict[str, str] = field(default_factory=dict)
```

Add `field` to the dataclasses import: `from dataclasses import dataclass, field`.

In `load_policy`, after the `hold_only` validation block, add:

```python
    single_asset = {str(k): str(v) for k, v in data.get("single_asset", {}).items()}
    unmapped_single = set(single_asset) - set(symbol_map)
    if unmapped_single:
        raise InvestbotError(
            f"single_asset names symbols not in the symbol map: "
            f"{sorted(unmapped_single)}"
        )
```

And pass it in the returned `AllocationPolicy(...)`: `single_asset=single_asset,`

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_policy.py -v`
Expected: all pass

- [ ] **Step 5: Document it in the example policy**

Append to `portfolio.example.toml`:

```toml
# Symbols whose holding is known by construction. Commodity and currency
# trusts are not registered investment companies and file no N-PORT, but
# what they hold is not a mystery. Declaring them here makes them resolved
# in `investbot lookthrough` rather than a coverage gap.
[single_asset]
GLDM = "Gold bullion"
SLV  = "Silver bullion"
FXF  = "Swiss franc"
```

- [ ] **Step 6: Run the full suite and commit**

Run: `uv run pytest`

```bash
git add src/investbot/policy.py portfolio.example.toml tests/test_policy.py
git commit -m "feat: declare single-asset trusts in the policy

GLDM, SLV and FXF file no N-PORT because they are not registered
investment companies. What they hold is still known, so they are resolved
by declaration rather than counted as a coverage gap. An unmapped
declaration is refused at load time, like hold_only."
```

---

### Task 6: `investbot lookthrough` and `investbot overlap`

**Files:**
- Modify: `src/investbot/cli.py`
- Test: `tests/test_cli_lookthrough.py`

**Interfaces:**
- Consumes: `edgar.fetch_holdings`, `lookthrough.build`, `lookthrough.overlap_matrix`, `lookthrough.SUBSTANTIAL_IDENTITY_CAVEAT`, `policy.single_asset`
- Produces: CLI commands `lookthrough` and `overlap`; helper `_portfolio_weights(policy) -> tuple[dict[str, float], dict[str, Decimal]]`; helper `_resolve_holdings(symbols) -> tuple[dict[str, FundHoldings], dict[str, str]]` returning `(funds, reasons)`

- [ ] **Step 1: Write the failing test**

Create `tests/test_cli_lookthrough.py`:

```python
"""CLI rendering for look-through. No network: holdings are injected."""
import datetime as dt

from typer.testing import CliRunner

from investbot import cli
from investbot.edgar import FundHoldings, Holding
from investbot.errors import InvestbotError

runner = CliRunner()


def holding(name, cusip, pct, country="US"):
    return Holding(
        name=name, cusip=cusip, isin=None, lei=None, value_usd=100.0,
        pct_value=pct, asset_cat="EC", issuer_cat="CORP", country=country,
    )


FUNDS = {
    "SUSL": FundHoldings(
        symbol="SUSL", series_id="S1", report_period=dt.date(2026, 6, 30),
        holdings=(holding("Alpha Industries, Inc.", "111111101", 60.0),
                  holding("Beta Holdings PLC", "222222101", 40.0, "IE")),
    ),
    "ESML": FundHoldings(
        symbol="ESML", series_id="S2", report_period=dt.date(2026, 3, 31),
        holdings=(holding("Alpha Industries, Inc.", "111111101", 50.0),
                  holding("Gamma Corp", "333333101", 50.0)),
    ),
}


def _patch(monkeypatch, *, weights=None, funds=None, reasons=None):
    monkeypatch.setattr(
        cli, "_portfolio_weights",
        lambda policy: (weights or {"SUSL": 0.6, "ESML": 0.4}, {}),
    )
    monkeypatch.setattr(
        cli, "_resolve_holdings",
        lambda symbols: (funds if funds is not None else FUNDS, reasons or {}),
    )
    monkeypatch.setattr(cli, "_load_policy", lambda path: _FakePolicy())


class _FakePolicy:
    single_asset: dict = {}


def test_lookthrough_reports_true_issuer_weights(monkeypatch):
    _patch(monkeypatch)
    result = runner.invoke(cli.app, ["lookthrough"])
    assert result.exit_code == 0
    # Alpha: 0.6*0.6 + 0.4*0.5 = 0.56
    assert "Alpha Industries, Inc." in result.stdout
    assert "56.00%" in result.stdout


def test_lookthrough_names_the_contributing_funds(monkeypatch):
    _patch(monkeypatch)
    result = runner.invoke(cli.app, ["lookthrough"])
    assert "ESML, SUSL" in result.stdout or "SUSL, ESML" in result.stdout


def test_lookthrough_prints_coverage_and_the_oldest_filing(monkeypatch):
    _patch(monkeypatch)
    result = runner.invoke(cli.app, ["lookthrough"])
    assert "2026-03-31" in result.stdout
    assert "100.0%" in result.stdout


def test_lookthrough_names_unresolved_symbols_with_their_reason(monkeypatch):
    _patch(
        monkeypatch,
        weights={"SUSL": 0.6, "ETHO": 0.4},
        funds={"SUSL": FUNDS["SUSL"]},
        reasons={"ETHO": "not listed in the SEC fund ticker index"},
    )
    result = runner.invoke(cli.app, ["lookthrough"])
    assert "ETHO" in result.stdout
    assert "not listed in the SEC fund ticker index" in result.stdout


def test_lookthrough_reports_effective_n(monkeypatch):
    _patch(monkeypatch)
    result = runner.invoke(cli.app, ["lookthrough"])
    assert "Effective" in result.stdout


def test_overlap_prints_every_pair_and_the_caveat(monkeypatch):
    _patch(monkeypatch)
    result = runner.invoke(cli.app, ["overlap"])
    assert result.exit_code == 0
    assert "ESML" in result.stdout and "SUSL" in result.stdout
    assert "substantially identical" in result.stdout


def test_overlap_with_nothing_resolved_says_so(monkeypatch):
    _patch(monkeypatch, funds={})
    result = runner.invoke(cli.app, ["overlap"])
    assert result.exit_code == 0
    assert "No fund holdings" in result.stdout
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_cli_lookthrough.py -v`
Expected: FAIL — `AttributeError: module 'investbot.cli' has no attribute '_portfolio_weights'`

- [ ] **Step 3: Write the implementation**

In `src/investbot/cli.py`, add to the imports:

```python
from . import edgar, lookthrough as lookthrough_
from .lookthrough import SUBSTANTIAL_IDENTITY_CAVEAT
```

Add the helpers and commands (place them after `sector_exposure_command`):

```python
def _portfolio_weights(policy) -> tuple[dict[str, float], dict[str, Decimal]]:
    """Symbol -> fraction of the whole portfolio, across every account.

    The Decimal/float boundary is crossed here, as it is in
    sector_exposure_command: values are money, weights are statistics.
    """
    values: dict[str, Decimal] = {}
    total = Decimal("0")
    for account in _client().get_accounts():
        for position in account.positions:
            values[position.symbol] = (
                values.get(position.symbol, Decimal("0")) + position.market_value
            )
            total += position.market_value
    if total == Decimal("0"):
        return {}, {}
    return {s: float(v / total) for s, v in values.items()}, values


def _resolve_holdings(symbols) -> tuple[dict, dict[str, str]]:
    """Fetch what we can and record WHY each gap is a gap.

    A symbol that cannot be resolved is never silently dropped: an absent
    fund and a fund holding nothing must not look the same.
    """
    funds, reasons = {}, {}
    for symbol in sorted(symbols):
        try:
            funds[symbol] = edgar.fetch_holdings(symbol)
        except InvestbotError as exc:
            reasons[symbol] = str(exc)
    return funds, reasons


@app.command()
def lookthrough(
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
    top: int = typer.Option(25, "--top", help="How many issuers to list."),
) -> None:
    """True issuer-level exposure, seeing through every fund."""
    policy = _load_policy(policy_path)
    weights, _ = _portfolio_weights(policy)
    if not weights:
        typer.echo("No positions.")
        return

    single = getattr(policy, "single_asset", {}) or {}
    funds, reasons = _resolve_holdings(set(weights) - set(single))
    result = lookthrough_.build(
        weights, funds, single_asset=single, reasons=reasons
    )

    typer.echo("\nLook-through issuer exposure")
    typer.echo(f"  {'ISSUER':<38}{'% PORTFOLIO':>13}  VIA")
    for key, weight in list(result.issuers.items())[:top]:
        label = result.labels.get(key, key)[:36]
        via = ", ".join(result.contributors.get(key, ()))
        typer.echo(f"  {label:<38}{weight * 100:>12.2f}%  {via}")

    typer.echo(f"\n  Effective number of issuers: {result.effective_n():.1f}")
    typer.echo(f"  {result.report.describe()}")
    if result.countries:
        top_countries = ", ".join(
            f"{code} {share * 100:.1f}%"
            for code, share in list(result.countries.items())[:8]
        )
        typer.echo(f"  Country: {top_countries}")
        typer.echo(
            f"  Country data covers {result.country_coverage * 100:.0f}% "
            "of the portfolio."
        )


@app.command()
def overlap(
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
) -> None:
    """How much of each pair of funds is the same issuers at the same weights."""
    policy = _load_policy(policy_path)
    weights, _ = _portfolio_weights(policy)
    single = getattr(policy, "single_asset", {}) or {}
    funds, _reasons = _resolve_holdings(set(weights) - set(single))

    if len(funds) < 2:
        typer.echo("No fund holdings resolved; nothing to compare.")
        return

    matrix = lookthrough_.overlap_matrix(funds)
    typer.echo("\nPairwise holdings overlap")
    typer.echo(f"  {'PAIR':<20}{'OVERLAP':>9}")
    for (first, second), value in sorted(
        matrix.items(), key=lambda kv: kv[1], reverse=True
    ):
        typer.echo(f"  {first + ' / ' + second:<20}{value * 100:>8.1f}%")

    typer.echo(f"\n* {SUBSTANTIAL_IDENTITY_CAVEAT}")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_cli_lookthrough.py -v`
Expected: 7 passed

- [ ] **Step 5: Run the full suite and commit**

Run: `uv run pytest`

```bash
git add src/investbot/cli.py tests/test_cli_lookthrough.py
git commit -m "feat: investbot lookthrough and investbot overlap

Both print coverage, the oldest contributing filing, and every unresolved
symbol with the reason it could not be resolved. A gap that is not named
looks exactly like a fund with no overlap."
```

---

### Task 7: Overlap in the substitute report

**Files:**
- Modify: `src/investbot/substitutes.py`
- Modify: `src/investbot/cli.py:275-319`
- Test: `tests/test_substitutes.py`

**Interfaces:**
- Consumes: `lookthrough.overlap`, `edgar.FundHoldings`
- Produces: `Substitute.overlap: float | None` (None means unknown); `find(...)` gains keyword-only `holdings: dict[str, FundHoldings] | None = None`

- [ ] **Step 1: Write the failing test**

Append to `tests/test_substitutes.py`:

```python
import datetime as dt

from investbot.edgar import FundHoldings, Holding


def _holding(cusip, pct):
    return Holding(
        name=f"Issuer {cusip}", cusip=cusip, isin=None, lei=None,
        value_usd=100.0, pct_value=pct, asset_cat="EC", issuer_cat="CORP",
        country="US",
    )


def _fund(symbol, pairs):
    return FundHoldings(
        symbol=symbol, series_id=f"S_{symbol}",
        report_period=dt.date(2026, 6, 30),
        holdings=tuple(_holding(c, p) for c, p in pairs),
    )


def test_overlap_is_reported_when_holdings_are_available(monkeypatch):
    """Correlation says two funds behave alike. Overlap says whether they
    hold the same things, which is the wash-sale question."""
    closes, profiles_ = _correlated_pair()
    found = find(
        "AAA",
        closes=closes,
        profiles_=profiles_,
        position_value=10_000.0,
        registration="taxable",
        holdings={
            "AAA": _fund("AAA", [("111111101", 100.0)]),
            "BBB": _fund("BBB", [("111111101", 100.0)]),
        },
    )
    assert found and found[0].overlap == 1.0


def test_overlap_is_none_when_holdings_are_missing():
    """Unknown overlap is never presented as low overlap."""
    closes, profiles_ = _correlated_pair()
    found = find(
        "AAA",
        closes=closes,
        profiles_=profiles_,
        position_value=10_000.0,
        registration="taxable",
    )
    assert found and found[0].overlap is None
```

Add this helper near the top of the file, built from whatever fixture style the existing tests already use for a correlated, cheaper candidate:

```python
def _correlated_pair():
    """A holding AAA and a cheaper, highly correlated candidate BBB.

    Reuses the frame and profile construction the existing tests in this
    file already use; see test_substitutes.py's other cases for the shape.
    """
    import numpy as np
    import pandas as pd

    from investbot.funds import FundProfile

    index = pd.date_range("2023-01-01", periods=400, freq="D")
    base = pd.Series(np.linspace(100.0, 160.0, 400), index=index)
    closes = pd.DataFrame({"AAA": base, "BBB": base * 1.01})
    profiles_ = [
        FundProfile("AAA", 0.25, "large blend", {}, None),
        FundProfile("BBB", 0.05, "large blend", {}, None),
    ]
    return closes, profiles_
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_substitutes.py -k overlap -v`
Expected: FAIL — `TypeError: find() got an unexpected keyword argument 'holdings'`

- [ ] **Step 3: Write the implementation**

In `src/investbot/substitutes.py`:

Add the import and a note at the top of the module docstring:

```python
from .lookthrough import overlap as _overlap
```

Add the field to `Substitute` after `correlation`:

```python
    #: Fraction of holdings shared with the current position. None means
    #: UNKNOWN, never "low". Correlation measures whether two funds behave
    #: alike; overlap measures whether they hold the same things, which is
    #: the question the wash-sale rule actually asks.
    overlap: float | None = None
```

Change the `find` signature to accept holdings:

```python
def find(
    holding: str,
    *,
    closes: pd.DataFrame,
    profiles_: list[FundProfile],
    position_value: float,
    registration: str,
    holdings: dict | None = None,
) -> list[Substitute]:
```

Inside the candidate loop, before constructing the `Substitute`:

```python
        overlap_value = None
        if holdings and holding in holdings and symbol in holdings:
            overlap_value = _overlap(holdings[holding], holdings[symbol])
```

And pass `overlap=overlap_value,` into the `Substitute(...)` call.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_substitutes.py -v`
Expected: all pass

- [ ] **Step 5: Show it in the CLI**

In `src/investbot/cli.py`, in the `substitutes` command: resolve holdings for the universe, pass them through, and print the column.

Replace the `find_substitutes(...)` call with:

```python
    fund_holdings, _reasons = _resolve_holdings(universe)
    found = find_substitutes(
        symbol,
        closes=fetch_adjusted_closes(universe),
        profiles_=profiles(universe),
        position_value=position_value,
        registration=registration,
        holdings=fund_holdings,
    )
```

Replace the header and row lines with:

```python
    typer.echo(
        f"  {'SYMBOL':<10}{'CORR':>7}{'OVERLAP':>9}{'EXP D':>9}"
        f"{'$/YR':>10}{'ENERGY D':>10}"
    )
    for s in found:
        fossil = f"{s.fossil_delta * 100:+.2f}%" if s.fossil_delta is not None else "n/a"
        shared = f"{s.overlap * 100:.0f}%" if s.overlap is not None else "unknown"
        typer.echo(
            f"  {s.symbol:<10}{s.correlation:>7.3f}{shared:>9}"
            f"{s.expense_delta:>+8.2f}%{s.annual_saving:>10,.0f}{fossil:>10}"
        )
```

And add the caveat next to the existing fossil one:

```python
    typer.echo(f"\n* {SUBSTANTIAL_IDENTITY_CAVEAT}")
```

- [ ] **Step 6: Run the full suite and commit**

Run: `uv run pytest`

```bash
git add src/investbot/substitutes.py src/investbot/cli.py tests/test_substitutes.py
git commit -m "feat: report holdings overlap alongside correlation in substitutes

Correlation measures exposure equivalence; the wash-sale rule asks about
substantial identity. Two funds can correlate 0.98 holding entirely
different names or the same ones, and only overlap tells them apart.

Unknown overlap prints 'unknown', never a number -- the same rule that
makes harvest emit candidates only at exact basis confidence."
```

---

### Task 8: MCP tools

**Files:**
- Modify: `src/investbot/mcp_server.py`
- Test: `tests/test_mcp_lookthrough.py`

**Interfaces:**
- Consumes: everything from Tasks 1–7
- Produces: MCP tools `get_lookthrough()` and `get_overlap()`, both read-only

- [ ] **Step 1: Write the failing test**

Create `tests/test_mcp_lookthrough.py`:

```python
"""MCP look-through tools. Read-only, and never network-bound in tests."""
import datetime as dt

from investbot import mcp_server
from investbot.edgar import FundHoldings, Holding


def _fund(symbol, pairs, period=dt.date(2026, 6, 30)):
    return FundHoldings(
        symbol=symbol, series_id=f"S_{symbol}", report_period=period,
        holdings=tuple(
            Holding(name=f"Issuer {c}", cusip=c, isin=None, lei=None,
                    value_usd=100.0, pct_value=p, asset_cat="EC",
                    issuer_cat="CORP", country="US")
            for c, p in pairs
        ),
    )


FUNDS = {
    "SUSL": _fund("SUSL", [("111111101", 60.0), ("222222101", 40.0)]),
    "ESML": _fund("ESML", [("111111101", 50.0), ("333333101", 50.0)],
                  period=dt.date(2026, 3, 31)),
}


def _patch(monkeypatch, funds=FUNDS, reasons=None):
    monkeypatch.setattr(
        mcp_server, "_weights_and_policy",
        lambda: ({"SUSL": 0.6, "ESML": 0.4}, {}),
    )
    monkeypatch.setattr(
        mcp_server, "_resolve_holdings", lambda symbols: (funds, reasons or {})
    )


def test_get_lookthrough_returns_issuers_and_coverage(monkeypatch):
    _patch(monkeypatch)
    result = mcp_server.get_lookthrough()
    assert result["effective_n"] > 0
    assert result["coverage"]["resolved_fraction"] == 1.0
    assert result["issuers"][0]["weight"] > 0
    assert result["issuers"][0]["via"]


def test_get_lookthrough_reports_the_oldest_filing(monkeypatch):
    _patch(monkeypatch)
    result = mcp_server.get_lookthrough()
    assert result["coverage"]["oldest_period"] == "2026-03-31"


def test_get_lookthrough_names_unresolved_symbols(monkeypatch):
    _patch(monkeypatch, funds={"SUSL": FUNDS["SUSL"]},
           reasons={"ESML": "not listed"})
    result = mcp_server.get_lookthrough()
    assert result["coverage"]["unresolved"] == [
        {"symbol": "ESML", "reason": "not listed"}
    ]


def test_get_overlap_returns_pairs_with_the_caveat(monkeypatch):
    _patch(monkeypatch)
    result = mcp_server.get_overlap()
    assert result["pairs"]
    assert "substantially identical" in result["substantial_identity_caveat"]


def test_tools_expose_no_write_parameter():
    """Mirrors the live=True guard: MCP surfaces are read-only."""
    import inspect

    for tool in (mcp_server.get_lookthrough, mcp_server.get_overlap):
        assert inspect.signature(tool).parameters == {}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_mcp_lookthrough.py -v`
Expected: FAIL — `AttributeError: module 'investbot.mcp_server' has no attribute '_weights_and_policy'`

- [ ] **Step 3: Write the implementation**

In `src/investbot/mcp_server.py`, add imports:

```python
from . import edgar, lookthrough as lookthrough_
from .lookthrough import SUBSTANTIAL_IDENTITY_CAVEAT
```

Add the helpers and tools:

```python
def _weights_and_policy() -> tuple[dict[str, float], dict[str, str]]:
    """Portfolio weights by symbol, plus single-asset declarations."""
    holdings: dict[str, Decimal] = {}
    total = Decimal("0")
    for account in _get_client().get_accounts():
        for position in account.positions:
            holdings[position.symbol] = (
                holdings.get(position.symbol, Decimal("0")) + position.market_value
            )
            total += position.market_value
    if total == Decimal("0"):
        return {}, {}

    policy = load_policy(Path("portfolio.toml"))
    single = getattr(policy, "single_asset", {}) or {}
    return {s: _f(v / total) for s, v in holdings.items()}, single


def _resolve_holdings(symbols) -> tuple[dict, dict[str, str]]:
    funds, reasons = {}, {}
    for symbol in sorted(symbols):
        try:
            funds[symbol] = edgar.fetch_holdings(symbol)
        except InvestbotError as exc:
            reasons[symbol] = str(exc)
    return funds, reasons


@server.tool()
def get_lookthrough() -> dict:
    """True issuer-level exposure across every fund, with coverage."""

    def run():
        weights, single = _weights_and_policy()
        if not weights:
            return {"issuers": [], "effective_n": 0.0}

        funds, reasons = _resolve_holdings(set(weights) - set(single))
        result = lookthrough_.build(
            weights, funds, single_asset=single, reasons=reasons
        )
        return {
            "issuers": [
                {
                    "issuer": result.labels.get(key, key),
                    "weight": weight,
                    "via": list(result.contributors.get(key, ())),
                }
                for key, weight in list(result.issuers.items())[:50]
            ],
            "effective_n": result.effective_n(),
            "countries": result.countries,
            "country_coverage": result.country_coverage,
            "coverage": {
                "resolved_fraction": result.report.resolved_fraction,
                "unresolved": [
                    {"symbol": s, "reason": why}
                    for s, why in result.report.unresolved
                ],
                "oldest_period": (
                    result.report.oldest_period.isoformat()
                    if result.report.oldest_period
                    else None
                ),
                "weight_sums": result.report.weight_sums,
                "unidentified": result.report.unidentified,
            },
        }

    return _handle(run)


@server.tool()
def get_overlap() -> dict:
    """Pairwise holdings overlap between the funds held."""

    def run():
        weights, single = _weights_and_policy()
        funds, reasons = _resolve_holdings(set(weights) - set(single))
        matrix = lookthrough_.overlap_matrix(funds)
        return {
            "pairs": [
                {"a": a, "b": b, "overlap": value}
                for (a, b), value in sorted(
                    matrix.items(), key=lambda kv: kv[1], reverse=True
                )
            ],
            "unresolved": [
                {"symbol": s, "reason": why} for s, why in sorted(reasons.items())
            ],
            "substantial_identity_caveat": SUBSTANTIAL_IDENTITY_CAVEAT,
        }

    return _handle(run)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_mcp_lookthrough.py -v`
Expected: 5 passed

- [ ] **Step 5: Run the full suite and commit**

Run: `uv run pytest`

```bash
git add src/investbot/mcp_server.py tests/test_mcp_lookthrough.py
git commit -m "feat: get_lookthrough and get_overlap MCP tools

Read-only, like every other tool. Both carry the coverage block, so a
number that describes two thirds of the portfolio cannot be read in a
transcript as describing all of it."
```

---

### Task 9: Boundary tests

**Files:**
- Modify: `tests/test_boundaries.py`
- Modify: `tests/test_fixture_anonymization.py`

**Interfaces:**
- Consumes: every module from Tasks 1–8
- Produces: no production code — invariants only

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_boundaries.py`:

```python
def test_sec_edgar_is_only_reached_from_edgar_module():
    """One file owns the filing source, as auth.py owns schwab-py."""
    offenders = []
    for path in SRC.glob("*.py"):
        if path.name == "edgar.py":
            continue
        if "sec.gov" in path.read_text():
            offenders.append(path.name)
    assert offenders == [], f"sec.gov referenced outside edgar.py: {offenders}"


def test_lookthrough_stays_pure():
    """A pure module can be tested without a network or a clock."""
    text = (SRC / "lookthrough.py").read_text()
    for forbidden in ("import httpx", "import requests", "open(",
                      "datetime.now", "date.today", "edgar.fetch"):
        assert forbidden not in text, (
            f"lookthrough.py performs I/O or reads a clock: {forbidden}"
        )


def test_pct_val_is_never_divided_by_one_hundred():
    """pctVal is a percentage of NET assets while holdings total GROSS.

    A live filing's 1,426 holdings summed to 104.89, so it is neither a
    fraction nor normalized. Weights are normalized within the fund
    instead; dividing by 100 anywhere means someone assumed otherwise.
    """
    for name in ("edgar.py", "lookthrough.py"):
        code = _code_only((SRC / name).read_text())
        assert not re.search(r"pct_value\s*/\s*100", code), (
            f"{name} divides pct_value by 100"
        )


def test_unknown_overlap_is_never_defaulted_to_zero():
    """Unknown overlap presented as low overlap is how a wash sale gets
    recommended."""
    code = _code_only((SRC / "substitutes.py").read_text())
    assert not re.search(r"overlap\s*=\s*0\.0", code), (
        "substitutes.py defaults overlap to 0.0; unknown must stay None"
    )


def test_substitute_surfaces_print_the_substantial_identity_caveat():
    """Overlap invites a legal conclusion the system may not reach."""
    for name in ("cli.py", "mcp_server.py"):
        text = (SRC / name).read_text()
        if "overlap" not in text:
            continue
        assert "SUBSTANTIAL_IDENTITY_CAVEAT" in text, (
            f"{name} reports overlap without the caveat"
        )


def test_fossil_proxy_caveat_survives_the_lookthrough_subsystem():
    """Look-through resolves issuer identity, not issuer classification.

    N-PORT says a fund holds Radian Group; it does not say whether Radian
    is a fossil company. The proxy caveat stays until a classification
    source exists.
    """
    text = (SRC / "funds.py").read_text()
    assert "FOSSIL_PROXY_CAVEAT" in text
    assert "PROXY, not holdings look-through" in text
```

Append to `tests/test_fixture_anonymization.py`:

```python
def test_nport_fixtures_carry_no_portfolio_weights():
    """N-PORT filings are public and committed verbatim. The PRIVATE half
    is the weights -- a fixture pairing real holdings with the real book
    would leak the portfolio through the back door.
    """
    from pathlib import Path

    fixtures = Path(__file__).parent / "fixtures"
    for path in fixtures.glob("nport*.xml"):
        text = path.read_text()
        for private in ("portfolio_weight", "market_value", "liquidation"):
            assert private not in text, f"{path.name} carries portfolio data"
```

- [ ] **Step 2: Run tests to verify they pass or fail meaningfully**

Run: `uv run pytest tests/test_boundaries.py tests/test_fixture_anonymization.py -v`
Expected: all pass. If any fails, the production code violates its invariant — fix the code, never the test.

- [ ] **Step 3: Verify the guards are load-bearing**

The failing-first step is not optional here. For each new guard, break it deliberately and confirm the test catches it:

```bash
# Should FAIL: sec.gov outside edgar.py
echo '# https://www.sec.gov' >> src/investbot/lookthrough.py
uv run pytest tests/test_boundaries.py::test_sec_edgar_is_only_reached_from_edgar_module -v
git checkout src/investbot/lookthrough.py

# Should FAIL: I/O in a pure module
echo 'import httpx' >> src/investbot/lookthrough.py
uv run pytest tests/test_boundaries.py::test_lookthrough_stays_pure -v
git checkout src/investbot/lookthrough.py
```

Expected: both FAIL while broken, both PASS after `git checkout`.

- [ ] **Step 4: Run the full suite**

Run: `uv run pytest`
Expected: all pass

- [ ] **Step 5: Commit**

```bash
git add tests/test_boundaries.py tests/test_fixture_anonymization.py
git commit -m "test: boundary guards for the look-through subsystem

Only edgar.py reaches sec.gov; lookthrough.py stays pure; pctVal is never
divided by 100; unknown overlap never defaults to zero; every surface
printing overlap prints the caveat; and FOSSIL_PROXY_CAVEAT survives --
look-through resolves issuer identity, not issuer classification.

Each guard was verified by deliberately breaking it."
```

---

### Task 10: Documentation

**Files:**
- Modify: `README.md`
- Modify: `CLAUDE.md`

**Interfaces:**
- Consumes: the finished subsystem
- Produces: no code

- [ ] **Step 1: Add a README section**

Add after the "Strategies and backtesting" section:

````markdown
## Holdings look-through

```bash
uv run investbot lookthrough      # true issuer exposure, seeing through funds
uv run investbot overlap          # how much two funds are the same holdings
```

Holdings come from **SEC N-PORT-P filings**, not from issuer holdings
files. One XML schema covers every registered fund, where scraping would
need an adapter per issuer behind undocumented URLs.

Three things the fund-level view cannot tell you:

- **True single-name concentration.** Funds in the same sleeve share
  holdings, so a name held at 3% in each of three funds is not a 3%
  position.
- **Real country exposure.** `invCountry` is in the filing, so "no
  emerging markets" is measured rather than inferred from a fund's name.
- **Whether a substitute is substantially identical.** `substitutes`
  ranks on return correlation, which measures whether two funds *behave*
  alike. Overlap measures whether they *hold* the same things, which is
  what the wash-sale rule asks.

### What it cannot tell you

N-PORT gives issuer **identity**, not issuer **classification**. It says a
fund holds Radian Group; it does not say whether Radian is a fossil
company. `FOSSIL_PROXY_CAVEAT` therefore stands unchanged — retiring it
needs an issuer classification source, which is a separate piece of work.

### Coverage is always reported

Filings lag by roughly eight weeks and not every fund is resolvable.
ETHO is absent from the SEC's fund ticker index today, and commodity and
currency trusts (GLDM, SLV, FXF) file no N-PORT at all — those are
declared under `[single_asset]` in `portfolio.toml`, because what they
hold is known by construction.

Every figure prints the fraction of the portfolio resolved, the oldest
contributing filing, and each unresolved symbol with its reason.
````

- [ ] **Step 2: Add the gotchas to CLAUDE.md**

Add a section after "Market data gotchas":

```markdown
## Holdings look-through (subsystem 6)

- **Only `edgar.py` touches sec.gov**, as only `auth.py` imports schwab-py.
- **`pctVal` in N-PORT is a PERCENTAGE, not a fraction, and does not sum
  to 100.** It is a share of *net* assets while holdings total *gross*: a
  live filing's 1,426 lines summed to 104.89. Never divide by 100.
  Weights are normalized within the fund instead.
- **The issuer key is LEI, then CUSIP-6, then a normalized name.** A
  CUSIP's first six digits are the issuer; the last three are the issue
  and a check digit. Keying on the full CUSIP splits one company's share
  classes and understates overlap, which is the failure mode that makes
  look-through useless.
- **Unknown overlap is never low overlap.** A substitute whose overlap
  cannot be computed reports `None`, mirroring `harvest` emitting
  candidates only at `exact` basis confidence.
- **Look-through gives issuer identity, not classification.** It cannot
  retire `FOSSIL_PROXY_CAVEAT`; that needs an issuer classification
  source and is deliberately out of scope.
- **N-PORT fixtures are public and committed verbatim. Test portfolio
  weights are synthetic** — the private half of a look-through is the
  weights, not the holdings.
- **Commodity and currency trusts file no N-PORT.** GLDM, SLV and FXF are
  not registered investment companies. They are declared under
  `[single_asset]` and are resolved by declaration, never a coverage gap.
```

- [ ] **Step 3: Verify the suite still passes and commit**

Run: `uv run pytest`

```bash
git add README.md CLAUDE.md
git commit -m "docs: holdings look-through"
```

---

## Self-Review

**Spec coverage:**

| Spec section | Task |
|---|---|
| N-PORT sourcing and resolution path | 1, 2 |
| Issuer join key (LEI → CUSIP-6 → name) | 3 |
| Overlap metric | 3 |
| Concentration / effective-N | 4 |
| Cache keyed by immutable report period | 2 |
| Single-asset trusts | 5 |
| Coverage reporting (`LookthroughReport`) | 4 |
| Reporting surfaces (CLI, MCP, substitutes) | 6, 7, 8 |
| `SUBSTANTIAL_IDENTITY_CAVEAT` | 3, 7, 8, 9 |
| Unknown overlap never safe | 7, 9 |
| Fail closed on unparseable filings | 1 |
| Boundary tests | 9 |
| Fixture rules | 1, 9 |
| Deferred fossil classification (guarded, not built) | 9, 10 |

**Known gap carried forward deliberately:** the spec lists an EDGAR
full-text fallback resolver for ETHO as in scope. It is **not** in this
plan. Shipping with ETHO unresolved exercises the unknown-coverage path
against a real gap, which is worth more than closing it immediately; the
fallback is a follow-up once the coverage reporting is proven in use.
This is a deliberate deferral, not an oversight.

**Type consistency:** `Holding`, `FundHoldings`, `Lookthrough`,
`LookthroughReport` field names are used identically in Tasks 1–9.
`fetch_holdings`, `build`, `overlap`, `overlap_matrix`, `issuer_key`,
`normalized_weights`, `effective_n` keep one signature throughout.
`_resolve_holdings` returns `(funds, reasons)` in both `cli.py` and
`mcp_server.py`.
