import pandas as pd
import pytest

from investbot.errors import ParseError
from investbot.yahoo import fetch_adjusted_closes, fetch_fund_metadata


def fake_frame(symbols, days=5):
    """Mimic yf.download: MultiIndex (Price, Ticker) even for one symbol."""
    index = pd.date_range("2026-01-01", periods=days, freq="D")
    data = {}
    for price in ["Close", "High", "Low", "Open", "Volume"]:
        for i, symbol in enumerate(symbols):
            data[(price, symbol)] = [100.0 + i * 10 + d for d in range(days)]
    columns = pd.MultiIndex.from_tuples(list(data), names=["Price", "Ticker"])
    return pd.DataFrame(data, index=index, columns=columns)


def test_returns_one_column_per_symbol(tmp_path):
    df = fetch_adjusted_closes(["SPY", "TIP"], cache_dir=tmp_path,
                               downloader=lambda syms, **kw: fake_frame(syms))
    assert list(df.columns) == ["SPY", "TIP"]
    assert len(df) == 5


def test_single_symbol_multiindex_is_flattened(tmp_path):
    df = fetch_adjusted_closes(["SPY"], cache_dir=tmp_path,
                               downloader=lambda syms, **kw: fake_frame(syms))
    assert list(df.columns) == ["SPY"]


def test_index_is_timezone_naive(tmp_path):
    df = fetch_adjusted_closes(["SPY"], cache_dir=tmp_path,
                               downloader=lambda syms, **kw: fake_frame(syms))
    assert df.index.tz is None


def test_second_call_hits_the_cache_not_the_network(tmp_path):
    calls = []

    def counting(syms, **kw):
        calls.append(syms)
        return fake_frame(syms)

    fetch_adjusted_closes(["SPY"], cache_dir=tmp_path, downloader=counting)
    fetch_adjusted_closes(["SPY"], cache_dir=tmp_path, downloader=counting)
    assert len(calls) == 1


def test_cache_is_per_symbol_so_a_new_symbol_fetches_only_itself(tmp_path):
    requested = []

    def counting(syms, **kw):
        requested.append(list(syms))
        return fake_frame(syms)

    fetch_adjusted_closes(["SPY"], cache_dir=tmp_path, downloader=counting)
    fetch_adjusted_closes(["SPY", "TIP"], cache_dir=tmp_path, downloader=counting)
    assert requested[1] == ["TIP"]


def test_cached_values_round_trip(tmp_path):
    first = fetch_adjusted_closes(["SPY"], cache_dir=tmp_path,
                                  downloader=lambda syms, **kw: fake_frame(syms))
    second = fetch_adjusted_closes(
        ["SPY"], cache_dir=tmp_path,
        downloader=lambda syms, **kw: pytest.fail("should not refetch"))
    pd.testing.assert_series_equal(first["SPY"], second["SPY"])


def test_empty_response_fails_closed(tmp_path):
    with pytest.raises(ParseError):
        fetch_adjusted_closes(["NOPE"], cache_dir=tmp_path,
                              downloader=lambda syms, **kw: pd.DataFrame())


def test_missing_close_column_fails_closed(tmp_path):
    bad = pd.DataFrame(
        {("Open", "SPY"): [1.0]},
        index=pd.date_range("2026-01-01", periods=1),
        columns=pd.MultiIndex.from_tuples([("Open", "SPY")], names=["Price", "Ticker"]),
    )
    with pytest.raises(ParseError):
        fetch_adjusted_closes(["SPY"], cache_dir=tmp_path,
                              downloader=lambda syms, **kw: bad)


class FakeTicker:
    def __init__(self, symbol):
        self.symbol = symbol
        self.info = {"netExpenseRatio": 0.1, "category": "Large Blend"}

    @property
    def funds_data(self):
        class FD:
            sector_weightings = {"energy": 0.0211, "technology": 0.35}
        return FD()


def test_fund_metadata_extracts_expense_and_sectors(tmp_path):
    meta = fetch_fund_metadata("SUSL", cache_dir=tmp_path, ticker_factory=FakeTicker)
    assert meta["expense_ratio"] == 0.1
    assert meta["sector_weights"]["energy"] == 0.0211
    assert meta["category"] == "Large Blend"


def test_missing_expense_ratio_is_none_not_zero(tmp_path):
    """SWVXX has no expense ratio. None means unknown; 0.0 would be a lie."""

    class NoExpense(FakeTicker):
        def __init__(self, symbol):
            super().__init__(symbol)
            self.info = {"category": "Money Market"}

    meta = fetch_fund_metadata("SWVXX", cache_dir=tmp_path, ticker_factory=NoExpense)
    assert meta["expense_ratio"] is None


def test_absent_sector_data_is_empty_dict(tmp_path):
    class NoSectors(FakeTicker):
        @property
        def funds_data(self):
            raise RuntimeError("no fund data for this instrument")

    meta = fetch_fund_metadata("SLV", cache_dir=tmp_path, ticker_factory=NoSectors)
    assert meta["sector_weights"] == {}


def test_fund_metadata_is_cached(tmp_path):
    calls = []

    class Counting(FakeTicker):
        def __init__(self, symbol):
            calls.append(symbol)
            super().__init__(symbol)

    fetch_fund_metadata("SUSL", cache_dir=tmp_path, ticker_factory=Counting)
    fetch_fund_metadata("SUSL", cache_dir=tmp_path, ticker_factory=Counting)
    assert len(calls) == 1


def test_downloader_defaults_to_full_history(monkeypatch, tmp_path):
    """yf.download defaults to one month; a backtest on 24 rows is worthless."""
    captured = {}

    def fake_yf_download(symbols, **kwargs):
        captured.update(kwargs)
        return fake_frame(list(symbols))

    monkeypatch.setattr("investbot.yahoo.yf.download", fake_yf_download)
    fetch_adjusted_closes(["SPY"], cache_dir=tmp_path)
    assert captured.get("period") == "max"
    assert captured.get("auto_adjust") is True


def test_explicit_period_overrides_the_default(monkeypatch, tmp_path):
    captured = {}

    def fake_yf_download(symbols, **kwargs):
        captured.update(kwargs)
        return fake_frame(list(symbols))

    monkeypatch.setattr("investbot.yahoo.yf.download", fake_yf_download)
    fetch_adjusted_closes(["SPY"], cache_dir=tmp_path, period="5d")
    assert captured.get("period") == "5d"
