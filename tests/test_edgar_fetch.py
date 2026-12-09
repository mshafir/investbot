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


def test_requests_identify_themselves_to_sec(monkeypatch):
    """EDGAR requires a User-Agent with contact information -- the USER'S,
    not the maintainer's. It used to be hardcoded to one person's email,
    which shipped that address in the package and misattributed every
    other user's traffic to them."""
    monkeypatch.setenv("INVESTBOT_EDGAR_CONTACT", "someone@example.com")
    assert edgar.user_agent() == "investbot (someone@example.com)"


def test_an_unset_contact_refuses_rather_than_sending_a_placeholder(monkeypatch):
    """SEC policy asks for real contact information. A default like
    'user@example.com' satisfies the letter and violates the point, and a
    request with no User-Agent at all is refused by EDGAR with a 403 that
    reads as a bug. Fail closed with a message that says what to set."""
    monkeypatch.delenv("INVESTBOT_EDGAR_CONTACT", raising=False)
    with pytest.raises(InvestbotError, match="INVESTBOT_EDGAR_CONTACT"):
        edgar.user_agent()


def test_no_contact_address_is_hardcoded_in_the_module():
    """Decorators use '@' too, so look for something email-shaped."""
    import re
    from pathlib import Path

    source = Path(edgar.__file__).read_text()
    addresses = set(re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", source))
    assert addresses <= {"you@example.com"}, addresses


def test_ticker_resolves_to_both_cik_and_series(tmp_path):
    """They are not interchangeable: the filing index is queried by series,
    the archive path is addressed by CIK."""
    assert edgar.ticker_to_cik_series(
        "SUSL", fetch=FakeFetcher(), cache_dir=tmp_path
    ) == ("1100663", "S000065418")


def test_filing_url_is_addressed_by_cik_not_series(tmp_path):
    """Passing the series id here returns 404 live, and a stubbed fetcher
    cannot see that -- so assert the URL shape directly."""
    fetcher = FakeFetcher()
    edgar.fetch_holdings("SUSL", fetch=fetcher, cache_dir=tmp_path)
    archive = [u for u in fetcher.urls if "/Archives/" in u]
    assert archive == [
        "https://www.sec.gov/Archives/edgar/data/1100663/"
        "000100472626006449/primary_doc.xml"
    ]


def test_transient_server_errors_are_retried(monkeypatch):
    """EDGAR returned a 503 mid-run on 2026-08-25. Retrying is safe here
    because every EDGAR request is an idempotent GET."""
    monkeypatch.setenv("INVESTBOT_EDGAR_CONTACT", "t@example.com")

    class Flaky:
        def __init__(self):
            self.calls = 0

        def get(self, url, **kwargs):
            self.calls += 1
            return _Response(503 if self.calls < 3 else 200)

    class _Response:
        def __init__(self, status_code):
            self.status_code = status_code
            self.text = "ok"

        def raise_for_status(self):
            if self.status_code >= 400:
                raise AssertionError(f"raised on {self.status_code}")

    flaky = Flaky()
    edgar.httpx = flaky  # type: ignore[attr-defined]
    try:
        assert edgar._default_fetch("https://x", sleep=lambda _: None) == "ok"
        assert flaky.calls == 3
    finally:
        import httpx as real_httpx

        edgar.httpx = real_httpx  # type: ignore[attr-defined]


#: The values browse-edgar accepts for `count`, from its own 400 response
#: (2026-12-09): "Count must be one of: 10, 20, ... 100, 500."
_EDGAR_COUNTS = {"10", "20", "30", "40", "50", "60", "70", "80", "90", "100", "500"}


def test_filing_index_asks_for_a_count_edgar_accepts(tmp_path):
    """count=5 started returning HTTP 400 and broke `investbot substitutes`
    for every fund. A stubbed fetcher answers any URL, so assert the query
    directly."""
    from urllib.parse import parse_qs, urlparse

    fetcher = FakeFetcher()
    edgar.fetch_holdings("SUSL", fetch=fetcher, cache_dir=tmp_path)
    index = [u for u in fetcher.urls if "browse-edgar" in u]
    assert len(index) == 1
    query = parse_qs(urlparse(index[0]).query, keep_blank_values=True)
    assert query["count"][0] in _EDGAR_COUNTS
    assert query["type"] == ["NPORT-P"]
    assert query["output"] == ["atom"]
