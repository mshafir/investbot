"""Backtest metrics.

Float, deliberately: these are statistical summaries of a long series, not
money that settles. See the Decimal boundary rule in CLAUDE.md.
"""
import numpy as np
import pandas as pd

TRADING_DAYS = 252


def _years(equity: pd.Series) -> float:
    if len(equity) < 2:
        return 0.0
    span = (equity.index[-1] - equity.index[0]).days
    return max(span / 365.25, 1e-9)


def total_return(equity: pd.Series) -> float:
    if len(equity) < 2 or equity.iloc[0] == 0:
        return 0.0
    return float(equity.iloc[-1] / equity.iloc[0] - 1.0)


def annualized_return(equity: pd.Series) -> float:
    if len(equity) < 2 or equity.iloc[0] <= 0:
        return 0.0
    growth = float(equity.iloc[-1] / equity.iloc[0])
    return growth ** (1.0 / _years(equity)) - 1.0


def volatility(equity: pd.Series) -> float:
    """Annualized standard deviation of daily returns."""
    if len(equity) < 3:
        return 0.0
    daily = equity.pct_change().dropna()
    if daily.empty:
        return 0.0
    return float(daily.std() * np.sqrt(TRADING_DAYS))


def max_drawdown(equity: pd.Series) -> float:
    """Worst peak-to-trough decline, as a non-positive fraction."""
    if len(equity) < 2:
        return 0.0
    return float((equity / equity.cummax() - 1.0).min())


def turnover(traded_notional: float, equity: pd.Series) -> float:
    """Traded notional per unit of average equity, per year."""
    if len(equity) < 2:
        return 0.0
    average_equity = float(equity.mean())
    if average_equity == 0:
        return 0.0
    return traded_notional / average_equity / _years(equity)


def summarize(equity: pd.Series, traded_notional: float) -> dict:
    return {
        "total_return": total_return(equity),
        "annualized_return": annualized_return(equity),
        "volatility": volatility(equity),
        "max_drawdown": max_drawdown(equity),
        "turnover": turnover(traded_notional, equity),
    }
