"""Fund expense ratios and a fossil-fuel exposure proxy.

The fossil number is a GICS sector weight, not holdings look-through. Every
surface that reports it must print FOSSIL_PROXY_CAVEAT alongside.
"""
from dataclasses import dataclass, field
from pathlib import Path

from .yahoo import CACHE_DIR, fetch_fund_metadata

FOSSIL_PROXY_CAVEAT = (
    "PROXY, not holdings look-through: computed from the GICS energy sector "
    "weight. It excludes fossil-fired utilities (a fund's utilities weight may "
    "be nuclear or renewable), and says nothing about fossil reserves. Useful "
    "for comparing two funds; not a fossil-free certification."
)


@dataclass(frozen=True)
class FundProfile:
    symbol: str
    expense_ratio: float | None
    category: str
    sector_weights: dict
    #: GICS energy sector weight. None means unknown, never assume zero.
    fossil_proxy: float | None


def profile(symbol: str, *, cache_dir: Path = CACHE_DIR, fetch=None) -> FundProfile:
    meta = (fetch or fetch_fund_metadata)(symbol, cache_dir=cache_dir)
    weights = meta.get("sector_weights") or {}
    return FundProfile(
        symbol=symbol,
        expense_ratio=meta.get("expense_ratio"),
        category=meta.get("category", ""),
        sector_weights=weights,
        # Absent sector data means unknown; claiming 0.0 would assert the fund
        # is fossil-free, which we have not established.
        fossil_proxy=weights.get("energy") if weights else None,
    )


def profiles(symbols, *, cache_dir: Path = CACHE_DIR, fetch=None) -> list[FundProfile]:
    return [profile(s, cache_dir=cache_dir, fetch=fetch) for s in symbols]


def _weighted(weights: dict, found: list[FundProfile], attribute: str):
    """Weighted mean over profiles with a known value, renormalized.

    Unknowns are excluded rather than treated as zero, so a fund with no data
    never drags an average toward a number nobody measured.
    """
    by_symbol = {p.symbol: p for p in found}
    total = total_weight = 0.0
    for symbol, weight in weights.items():
        candidate = by_symbol.get(symbol)
        if candidate is None:
            continue
        value = getattr(candidate, attribute)
        if value is None:
            continue
        total += float(weight) * float(value)
        total_weight += float(weight)
    return total / total_weight if total_weight else None


def weighted_expense_ratio(weights: dict, found: list[FundProfile]) -> float | None:
    return _weighted(weights, found, "expense_ratio")


def weighted_fossil_proxy(weights: dict, found: list[FundProfile]) -> float | None:
    return _weighted(weights, found, "fossil_proxy")


@dataclass(frozen=True)
class SectorExposure:
    """Look-through sector weights, with an honest coverage figure.

    Bonds, metals, currency funds and cash report no sector data at all, so a
    sector number without its coverage is misleading -- it silently describes
    only part of the portfolio.
    """

    #: Sector -> fraction of the WHOLE portfolio, largest first.
    sectors: dict[str, float]
    #: Fraction of the portfolio that reported any sector data.
    coverage: float
    #: Symbols contributing no sector data.
    uncovered: tuple[str, ...]

    def share_of_covered(self, sector: str) -> float:
        """Sector as a fraction of the covered sleeve rather than the total."""
        if self.coverage <= 0:
            return 0.0
        return self.sectors.get(sector, 0.0) / self.coverage


def sector_exposure(weights: dict, found: list[FundProfile]) -> SectorExposure:
    """Weight each fund's sector breakdown by its share of the portfolio.

    This is the closest we get to holdings look-through. It is still built from
    sector weights, not holdings -- see FOSSIL_PROXY_CAVEAT for what that
    cannot tell you.
    """
    by_symbol = {p.symbol: p for p in found}
    totals: dict[str, float] = {}
    covered = 0.0
    uncovered: list[str] = []

    for symbol, weight in weights.items():
        profile_ = by_symbol.get(symbol)
        sector_weights = profile_.sector_weights if profile_ else None
        if not sector_weights:
            uncovered.append(symbol)
            continue
        covered += float(weight)
        for sector, share in sector_weights.items():
            totals[sector] = totals.get(sector, 0.0) + float(weight) * float(share)

    ordered = dict(sorted(totals.items(), key=lambda kv: kv[1], reverse=True))
    return SectorExposure(sectors=ordered, coverage=covered,
                          uncovered=tuple(uncovered))
