"""The only module that imports yfinance.

Yahoo's endpoint is unofficial and occasionally changes shape. Confining it
here means a break costs one file, exactly as schwab-py is confined to
auth.py. Results are cached to disk because yfinance is slow and this data is
immutable history.
"""
import os
import json
from pathlib import Path

import pandas as pd
import yfinance as yf

from .errors import ParseError

CACHE_DIR = Path(os.environ.get("INVESTBOT_CACHE_DIR", ".cache")) / "yahoo"


#: yf.download defaults to period="1mo" when no period is given, which would
#: silently backtest on ~24 rows. Always ask for everything available.
DEFAULT_PERIOD = "max"


def _default_downloader(symbols, **kwargs):
    kwargs.setdefault("period", DEFAULT_PERIOD)
    return yf.download(
        list(symbols), auto_adjust=True, progress=False, actions=False, **kwargs
    )


def _series_cache_path(cache_dir: Path, symbol: str) -> Path:
    return Path(cache_dir) / f"{symbol}.csv"


def _meta_cache_path(cache_dir: Path, symbol: str) -> Path:
    return Path(cache_dir) / f"{symbol}.meta.json"


def _extract_closes(frame: pd.DataFrame, symbols: list[str]) -> pd.DataFrame:
    """Pull the Close level out of yfinance's MultiIndex.

    yf.download returns MultiIndex (Price, Ticker) columns even for a single
    ticker, so this path is uniform.
    """
    if frame is None or frame.empty:
        raise ParseError(f"Yahoo returned no data for {symbols}.")
    if isinstance(frame.columns, pd.MultiIndex):
        if "Close" not in frame.columns.get_level_values(0):
            raise ParseError(f"Yahoo response for {symbols} has no Close column.")
        closes = frame["Close"]
    else:
        if "Close" not in frame.columns:
            raise ParseError(f"Yahoo response for {symbols} has no Close column.")
        closes = frame[["Close"]].copy()
        closes.columns = symbols
    closes = closes.copy()
    if getattr(closes.index, "tz", None) is not None:
        closes.index = closes.index.tz_localize(None)
    # A CSV round-trip drops the index freq, so strip it here too -- a cache
    # hit and a cache miss must return identically shaped frames. Real market
    # data is holiday-gapped and carries no freq anyway.
    if getattr(closes.index, "freq", None) is not None:
        closes.index = pd.DatetimeIndex(closes.index.values)
    return closes


def fetch_adjusted_closes(
    symbols, *, cache_dir: Path = CACHE_DIR, downloader=None, **kwargs
) -> pd.DataFrame:
    """Split- and dividend-adjusted closes, one float column per symbol.

    Adjusted closes are already net of fund expense ratios. Never subtract
    expense ratios from a series produced here.
    """
    downloader = downloader or _default_downloader
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)

    symbols = list(symbols)
    cached: dict[str, pd.Series] = {}
    missing: list[str] = []

    for symbol in symbols:
        path = _series_cache_path(cache_dir, symbol)
        if path.exists():
            frame = pd.read_csv(path, index_col=0, parse_dates=True)
            cached[symbol] = frame.iloc[:, 0]
        else:
            missing.append(symbol)

    if missing:
        closes = _extract_closes(downloader(missing, **kwargs), missing)
        for symbol in missing:
            if symbol not in closes.columns:
                raise ParseError(f"Yahoo returned no column for {symbol}.")
            series = closes[symbol].dropna()
            series.to_frame(symbol).to_csv(_series_cache_path(cache_dir, symbol))
            cached[symbol] = series

    return pd.DataFrame({s: cached[s] for s in symbols}).sort_index()


def fetch_fund_metadata(
    symbol: str, *, cache_dir: Path = CACHE_DIR, ticker_factory=None
) -> dict:
    """Expense ratio, category, and GICS sector weights for one fund.

    A missing expense ratio is None, never 0.0 -- unknown is not free.
    """
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = _meta_cache_path(cache_dir, symbol)
    if path.exists():
        return json.loads(path.read_text())

    ticker = (ticker_factory or yf.Ticker)(symbol)

    try:
        info = ticker.info or {}
    except Exception:
        info = {}

    try:
        # Commodity trusts and currency funds have no sector data at all.
        sector_weights = dict(ticker.funds_data.sector_weightings or {})
    except Exception:
        sector_weights = {}

    meta = {
        "symbol": symbol,
        "expense_ratio": info.get("netExpenseRatio")
        or info.get("annualReportExpenseRatio"),
        "category": info.get("category") or info.get("categoryName") or "",
        "sector_weights": sector_weights,
    }
    path.write_text(json.dumps(meta, indent=2))
    return meta
