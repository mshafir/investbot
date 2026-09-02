"""Total-return history assembly.

Three failure modes are handled explicitly rather than papered over, because
each would otherwise produce a plausible but wrong backtest: a symbol with no
data, a symbol whose history starts late, and a cash equivalent whose price
series carries none of its return.
"""
import datetime as dt
from dataclasses import dataclass

import pandas as pd

from .errors import InvestbotError
from .policy import AllocationPolicy

#: Trading days per year, for converting an annual yield to a daily accrual.
TRADING_DAYS = 252


@dataclass(frozen=True)
class CoverageReport:
    start: dt.date
    end: dt.date
    #: Symbols with no usable data at all, dropped from the history.
    excluded: tuple[str, ...]
    #: Symbols whose late start forced the common window to be shortened.
    truncated_by: tuple[str, ...]

    def describe(self) -> str:
        parts = [f"{self.start} to {self.end}"]
        if self.excluded:
            parts.append(f"EXCLUDED (no data): {', '.join(self.excluded)}")
        if self.truncated_by:
            parts.append(
                f"window shortened by late start of: {', '.join(self.truncated_by)}"
            )
        return " | ".join(parts)


def synthesize_cash_equivalent(
    index: pd.DatetimeIndex, annual_yield: float
) -> pd.Series:
    """A monotonically growing series accruing ``annual_yield`` per year.

    Money market funds hold NAV at 1.00 and distribute everything, so neither
    Schwab nor Yahoo shows their return. Modeling them as a price series that
    accrues the quoted yield is the only way a backtest sees that return.
    """
    daily = (1.0 + annual_yield) ** (1.0 / TRADING_DAYS)
    return pd.Series([daily**i for i in range(len(index))], index=index, dtype=float)


def build_history(
    symbols,
    *,
    policy: AllocationPolicy,
    cash_yields: dict[str, float],
    closes: pd.DataFrame,
) -> tuple[pd.DataFrame, CoverageReport]:
    """Assemble an aligned total-return frame plus an honest coverage report."""
    symbols = list(symbols)
    frame = closes.sort_index()

    usable, excluded = [], []
    for symbol in symbols:
        if symbol in policy.cash_equivalents:
            usable.append(symbol)
            continue
        if symbol not in frame.columns or frame[symbol].dropna().empty:
            excluded.append(symbol)
        else:
            usable.append(symbol)

    priced = [s for s in usable if s not in policy.cash_equivalents]
    if not usable or not priced:
        raise InvestbotError(f"No usable price history for any of: {symbols}")

    starts = {s: frame[s].dropna().index.min() for s in priced}
    ends = {s: frame[s].dropna().index.max() for s in priced}
    window_start, window_end = max(starts.values()), min(ends.values())
    if window_start > window_end:
        raise InvestbotError(
            f"Symbols share no overlapping date window: {sorted(starts)}"
        )

    latest = max(starts.values())
    truncated_by = (
        tuple(sorted(s for s, v in starts.items() if v == latest))
        if len(set(starts.values())) > 1
        else ()
    )

    window = frame.loc[window_start:window_end]

    out = {}
    for symbol in usable:
        if symbol in policy.cash_equivalents:
            if symbol not in cash_yields:
                raise InvestbotError(
                    f"{symbol} is a cash equivalent but has no declared yield. "
                    "Its return is entirely distributions and cannot be inferred."
                )
            out[symbol] = synthesize_cash_equivalent(window.index, cash_yields[symbol])
        else:
            out[symbol] = window[symbol]

    result = pd.DataFrame(out).dropna(how="any")
    if result.empty:
        raise InvestbotError("History is empty after aligning all symbols.")

    return result, CoverageReport(
        start=result.index.min().date(),
        end=result.index.max().date(),
        excluded=tuple(excluded),
        truncated_by=truncated_by,
    )
