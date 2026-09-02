"""Portfolio look-through: issuer exposure, fund overlap, country weights.

Pure. No I/O and no clock, so the same functions serve a report, a test,
and any future caller -- the rule rebalance.py already follows.

Float throughout, deliberately: these are statistical summaries of weights,
not money that settles. See the Decimal boundary rule in CLAUDE.md.
"""
import datetime as dt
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

        for key, share in normalized_weights(fund).items():
            issuers[key] = issuers.get(key, 0.0) + portfolio_weight * share
            contributors.setdefault(key, []).append(symbol)

        for holding in fund.holdings:
            key = issuer_key(holding)
            if key is not None and key not in labels and holding.name:
                labels[key] = holding.name

        # Country is weighted the same way, but carries its own coverage:
        # bonds, metals and cash report none, and averaging over only the
        # ones that do would silently describe part of the portfolio.
        country_total = sum(h.pct_value for h in fund.holdings if h.country)
        fund_total = sum(h.pct_value for h in fund.holdings)
        if fund_total > 0 and country_total > 0:
            country_covered += portfolio_weight * (country_total / fund_total)
            for holding in fund.holdings:
                if not holding.country:
                    continue
                share = holding.pct_value / country_total
                countries[holding.country] = (
                    countries.get(holding.country, 0.0) + portfolio_weight * share
                )

    return Lookthrough(
        issuers=dict(sorted(issuers.items(), key=lambda kv: kv[1], reverse=True)),
        labels=labels,
        contributors={k: tuple(v) for k, v in contributors.items()},
        countries=dict(sorted(countries.items(), key=lambda kv: kv[1], reverse=True)),
        country_coverage=country_covered,
        report=LookthroughReport(
            resolved_fraction=resolved,
            unresolved=tuple(unresolved),
            oldest_period=min(periods) if periods else None,
            weight_sums=weight_sums,
            unidentified=unidentified,
        ),
    )
