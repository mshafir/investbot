"""MCP tools exposing the portfolio to Claude.

Everything here is read-only. Money crosses the MCP boundary as float
because JSON has no decimal type -- Decimal is preserved everywhere the
arithmetic happens, and converted only at this outermost display edge.
"""
from decimal import Decimal

from mcp.server import MCPServer

import datetime as _dt
from pathlib import Path

from . import edgar, rebalance, simulate
from . import lookthrough as lookthrough_
from .lookthrough import SUBSTANTIAL_IDENTITY_CAVEAT
from .audit import DEFAULT_AUDIT_PATH, AuditLog
from .execute import execute_orders
from .risk import load_limits
from .funds import (
    FOSSIL_PROXY_CAVEAT,
    profiles,
    sector_exposure,
    weighted_expense_ratio,
    weighted_fossil_proxy,
)
from .history import build_history
from .policy import load_policy
from .state import state_from_account
from .substitutes import find as _find_substitutes
from .yahoo import fetch_adjusted_closes
from .analytics import (
    allocation_by_asset_type,
    allocation_by_symbol,
    cash_drag,
    concentration,
    largest_movers,
)
from .brokers import load_broker
from .brokers.protocol import Broker
from .config import load_settings
from .errors import InvestbotError

server = MCPServer(name="investbot", version="0.1.0")


def _get_broker() -> Broker:
    """The configured connector. Which one is Settings.broker's decision."""
    return load_broker(load_settings())


def _f(value: Decimal) -> float:
    """Convert Decimal to float at the JSON boundary only."""
    return float(value)


def _handle(fn):
    """Return structured errors so Claude sees why a call failed."""
    try:
        return fn()
    except InvestbotError as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


@server.tool()
def token_status() -> dict:
    """Report how much life the broker credential has left."""

    def run():
        status = _get_broker().token_status()
        return {
            "expires_at": status.expires_at.isoformat(),
            "hours_remaining": status.remaining.total_seconds() / 3600,
            "is_expired": status.is_expired,
            "needs_reauth_soon": status.needs_reauth_soon,
            "summary": status.describe(),
        }

    return _handle(run)


@server.tool()
def get_positions() -> dict:
    """List all holdings with quantity, market value, and unrealized P/L."""

    def run():
        return {
            "accounts": [
                {
                    "account": account.display_number,
                    "type": account.account_type,
                    "positions": [
                        {
                            "symbol": p.symbol,
                            "description": p.instrument.description,
                            "asset_type": p.instrument.asset_type,
                            "quantity": _f(p.quantity),
                            "average_price": _f(p.average_price),
                            "market_value": _f(p.market_value),
                            "unrealized_pl": (None if p.unrealized_pl is None
                                      else _f(p.unrealized_pl)),
                            "day_pl": _f(p.current_day_profit_loss),
                        }
                        for p in sorted(
                            account.positions,
                            key=lambda p: p.market_value,
                            reverse=True,
                        )
                    ],
                }
                for account in _get_broker().accounts()
            ]
        }

    return _handle(run)


@server.tool()
def get_balances() -> dict:
    """Cash, equity, buying power, and cash drag per account."""

    def run():
        return {
            "accounts": [
                {
                    "account": account.display_number,
                    "type": account.account_type,
                    "liquidation_value": _f(account.balances.liquidation_value),
                    "cash_balance": _f(account.balances.cash_balance),
                    "buying_power": _f(account.balances.buying_power),
                    "cash_drag": _f(cash_drag(account)),
                }
                for account in _get_broker().accounts()
            ]
        }

    return _handle(run)


@server.tool()
def get_allocation() -> dict:
    """Allocation by symbol and asset type, concentration, and top movers."""

    def run():
        accounts = []
        for account in _get_broker().accounts():
            accounts.append(
                {
                    "account": account.display_number,
                    "by_symbol": {
                        k: _f(v)
                        for k, v in allocation_by_symbol(account.positions).items()
                    },
                    "by_asset_type": {
                        k: _f(v)
                        for k, v in allocation_by_asset_type(account.positions).items()
                    },
                    "top5_concentration": _f(concentration(account.positions, top_n=5)),
                    "largest_movers": [
                        {"symbol": p.symbol, "day_pl": _f(p.current_day_profit_loss)}
                        for p in largest_movers(account.positions, limit=5)
                    ],
                }
            )
        return {"accounts": accounts}

    return _handle(run)


@server.tool()
def get_quotes(symbols: list[str]) -> dict:
    """Live tradable quotes for the given symbols. Requires the Market Data
    entitlement. A symbol the broker cannot quote is simply absent."""

    def run():
        return {
            "quotes": [
                {
                    "symbol": q.symbol,
                    "bid_price": _f(q.bid),
                    "ask_price": _f(q.ask),
                    "mid_price": _f(q.mid),
                    "spread_bp": _f(q.spread_bp),
                    "quote_time": q.quote_time.isoformat(),
                }
                for q in _get_broker().quotes(symbols).values()
            ]
        }

    return _handle(run)


def _policy():
    return load_policy(Path("portfolio.toml"))


@server.tool()
def get_drift() -> dict:
    """How far each asset class has drifted from its target weight."""

    def run():
        policy = _policy()
        accounts = []
        for account in _get_broker().accounts():
            state = state_from_account(account, as_of=_dt.date.today())
            if state.total_value() == Decimal("0"):
                continue
            weights = state.class_weights(policy)
            accounts.append({
                "account": account.display_number,
                "classes": {
                    name: {
                        "current": _f(weights[name]),
                        "target": _f(policy.target_of(name)),
                        "drift": _f(value),
                    }
                    for name, value in rebalance.drift(state, policy).items()
                },
            })
        return {"accounts": accounts}

    return _handle(run)


@server.tool()
def run_backtest(initial_cash: float = 100000.0) -> dict:
    """Compare rebalancing policies over dividend-adjusted history."""

    def run():
        policy = _policy()
        symbols = list(policy.symbols())
        closes = fetch_adjusted_closes(symbols)
        history, coverage = build_history(
            symbols, policy=policy, cash_yields=policy.cash_yields, closes=closes
        )
        results = simulate.compare(
            history, policy, initial_cash=Decimal(str(initial_cash))
        )
        return {
            "window": coverage.describe(),
            "excluded_symbols": list(coverage.excluded),
            "policies": [
                {"policy": r.label, "fills": len(r.fills), **r.metrics}
                for r in sorted(
                    results, key=lambda r: r.metrics["annualized_return"], reverse=True
                )
            ],
            "caveat": (
                "Historical comparison only; past ranking does not predict "
                "future ranking."
            ),
        }

    return _handle(run)


@server.tool()
def get_expense_analysis() -> dict:
    """Expense ratios and fossil-fuel proxy for current holdings."""

    def run():
        accounts = []
        for account in _get_broker().accounts():
            if not account.positions:
                continue
            total = sum((p.market_value for p in account.positions), Decimal("0"))
            if total == Decimal("0"):
                continue
            weights = {
                p.symbol: _f(p.market_value / total) for p in account.positions
            }
            found = profiles(list(weights))
            accounts.append({
                "account": account.display_number,
                "holdings": [
                    {
                        "symbol": p.symbol,
                        "weight": weights[p.symbol],
                        "expense_ratio": p.expense_ratio,
                        "fossil_proxy": p.fossil_proxy,
                    }
                    for p in found
                ],
                "blended_expense_ratio": weighted_expense_ratio(weights, found),
                "blended_fossil_proxy": weighted_fossil_proxy(weights, found),
            })
        return {"accounts": accounts, "fossil_proxy_caveat": FOSSIL_PROXY_CAVEAT}

    return _handle(run)


@server.tool()
def find_substitutes(symbol: str) -> dict:
    """Cheaper, similarly-behaved alternatives to a holding."""

    def run():
        policy = _policy()
        universe = sorted(set(policy.symbols()) | set(policy.candidates) | {symbol})
        position_value, registration = 0.0, "taxable"
        for account in _get_broker().accounts():
            for position in account.positions:
                if position.symbol == symbol:
                    position_value = _f(position.market_value)
                    registration = policy.registration_of(account.account_number[-4:])
        found = _find_substitutes(
            symbol,
            closes=fetch_adjusted_closes(universe),
            profiles_=profiles(universe),
            position_value=position_value,
            registration=registration,
        )
        return {
            "holding": symbol,
            "position_value": position_value,
            "registration": registration,
            "substitutes": [
                {
                    "symbol": s.symbol,
                    "correlation": s.correlation,
                    "expense_delta_pct": s.expense_delta,
                    "annual_saving_usd": s.annual_saving,
                    "fossil_proxy_delta": s.fossil_delta,
                    "tax_note": s.tax_note,
                }
                for s in found
            ],
            "fossil_proxy_caveat": FOSSIL_PROXY_CAVEAT,
        }

    return _handle(run)


@server.tool()
def get_sector_exposure() -> dict:
    """Look-through sector weights across every account, with coverage."""

    def run():
        holdings: dict[str, Decimal] = {}
        total = Decimal("0")
        for account in _get_broker().accounts():
            for position in account.positions:
                holdings[position.symbol] = (
                    holdings.get(position.symbol, Decimal("0"))
                    + position.market_value
                )
                total += position.market_value

        if total == Decimal("0"):
            return {"sectors": {}, "coverage": 0.0, "uncovered": []}

        weights = {s: _f(v / total) for s, v in holdings.items()}
        exposure = sector_exposure(weights, profiles(list(weights)))
        return {
            "sectors": exposure.sectors,
            "share_of_covered": {
                k: exposure.share_of_covered(k) for k in exposure.sectors
            },
            "coverage": exposure.coverage,
            "uncovered": sorted(exposure.uncovered),
            "fossil_proxy_caveat": FOSSIL_PROXY_CAVEAT,
        }

    return _handle(run)


@server.tool()
def get_harvest_candidates(min_loss: str = "100") -> dict:
    """Tax-loss harvest candidates with verified cost basis.

    Reports only. Nothing here places or previews an order.

    A position appears under `insufficient_basis` rather than as a candidate
    whenever the imported history cannot account for every share held --
    recommending a sale on an inferred basis would be a wrong tax return.
    """

    def run():
        import datetime as _dt

        from .ledger import DEFAULT_LEDGER_PATH, Ledger
        from .tlh import harvest_candidates

        policy = _policy()
        accounts = _get_broker().accounts()
        prices = {}
        for account in accounts:
            for position in account.positions:
                if position.quantity > 0:
                    prices[position.symbol] = (
                        position.market_value / position.quantity
                    )

        today = _dt.date.today()
        tax_advantaged = {
            a for a in policy.registrations if policy.is_tax_advantaged(a)
        }
        with Ledger(DEFAULT_LEDGER_PATH) as ledger:
            report = harvest_candidates(
                lots=ledger.lots(),
                prices=prices,
                as_of=today,
                acquisitions=ledger.acquisitions(
                    since=today - _dt.timedelta(days=400),
                    tax_advantaged=tax_advantaged,
                ),
                min_loss=Decimal(min_loss),
                scope=tuple(
                    sorted(a.display_number[-4:] for a in accounts)
                ),
            )

        return {
            "candidates": [
                {
                    "symbol": c.symbol,
                    "account": "****" + c.account,  # already last-4 in the ledger
                    "quantity": _f(c.quantity),
                    "cost_basis": _f(c.cost_basis),
                    "market_value": _f(c.market_value),
                    "loss": _f(c.loss),
                    "usable_loss": _f(c.net_loss),
                    "holding_period": c.holding_period,
                    "blockers": list(c.blockers),
                    "warnings": list(c.warnings),
                }
                for c in report.candidates
            ],
            "total_usable_loss": _f(report.total_harvestable),
            "insufficient_basis": [
                {"symbol": g.symbol, "reason": g.reason} for g in report.insufficient
            ],
            "wash_sale_scope": ["****" + a for a in report.scope],
            "note": (
                "Reporting only; no order is placed. Wash-sale checking covers "
                "only the listed accounts -- purchases elsewhere are invisible."
            ),
        }

    return _handle(run)


@server.tool()
def get_offset_plan() -> dict:
    """Which gains the available capital losses can absorb. Reports only.

    Once the $3,000 annual ordinary-income cap is used, a harvested loss
    buys no further deduction -- it buys permission to realise a gain.
    """

    def run():
        import datetime as _dt

        from .cli import resolve_prices
        from .brokers.schwab.exports import realized_summary
        from .ledger import DEFAULT_LEDGER_PATH, Ledger
        from .tlh import harvest_candidates, offset_plan

        policy = _policy()
        accounts = _get_broker().accounts()
        today = _dt.date.today()
        live, quantities = {}, {}
        for account in accounts:
            for position in account.positions:
                if position.quantity > 0:
                    live[position.symbol] = (
                        position.market_value / position.quantity
                    )
                    quantities[position.symbol] = position.quantity

        with Ledger(DEFAULT_LEDGER_PATH) as ledger:
            prices, _ = resolve_prices(
                holdings=ledger.holdings(), live=live, live_quantities=quantities
            )
            harvest = harvest_candidates(
                lots=ledger.lots(), prices=prices, as_of=today,
                acquisitions=ledger.acquisitions(
                    since=today - _dt.timedelta(days=400)),
                reinvesting=ledger.reinvesting_symbols(),
                hold_only=policy.hold_only,
            )
            realized = ledger.realized(since=_dt.date(today.year, 1, 1))
            banked = realized_summary(realized).net if realized else Decimal("0")
            budget = -(harvest.total_harvestable + banked)
            plan = offset_plan(
                lots=ledger.lots(), prices=prices, as_of=today, budget=budget
            )

        return {
            "harvestable_losses": _f(harvest.total_harvestable),
            "already_realized": _f(banked),
            "gain_budget": _f(budget),
            "lots": [
                {
                    "symbol": lo.symbol,
                    "open_date": lo.open_date.isoformat() if lo.open_date else None,
                    "quantity": _f(lo.quantity),
                    "market_value": _f(lo.market_value),
                    "gain": _f(lo.gain),
                    "gain_pct_of_proceeds": _f(lo.gain_ratio * 100),
                    "holding_period": lo.holding_period,
                    "fits_in_budget": lo.fits_in_budget,
                }
                for lo in plan.lots
            ],
            "gain_absorbed": _f(plan.absorbed),
            "capital_freed": _f(plan.proceeds_freed),
            "note": (
                "Reporting only; no order is placed. Wash-sale rules do not "
                "apply to gains. A lot with an unknown holding period has "
                "position-level basis and can be sold whole but not in part."
            ),
        }

    return _handle(run)


def _limits():
    return load_limits(Path("risk.toml"))


@server.tool()
def preview_orders() -> dict:
    """Show the orders rebalancing would place. NEVER places anything.

    This tool is structurally incapable of executing: it passes live=False and
    max_orders=0 unconditionally, and takes no parameter that could change
    that. Placing orders requires the CLI with an explicit --live flag.
    """

    def run():
        from .cli.trade import _execution_inputs

        inputs = _execution_inputs(_policy(), "portfolio.toml")
        proposals = inputs.pop("proposals")
        report = execute_orders(
            proposals,
            limits=_limits(),
            live=False,
            max_orders=0,
            audit=AuditLog(DEFAULT_AUDIT_PATH),
            **inputs,
        )
        return {
            "dry_run": True,
            "aborted": report.aborted,
            "abort_reason": report.abort_reason,
            "outcomes": [
                {
                    "symbol": o.symbol,
                    "side": o.side,
                    "status": o.status,
                    "detail": o.detail,
                    "notional": _f(o.notional) if o.notional is not None else None,
                }
                for o in report.outcomes
            ],
            "note": (
                "Preview only. Placing orders requires "
                "`investbot execute --live` with execution_enabled in risk.toml."
            ),
        }

    return _handle(run)


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()


def _weights_and_policy() -> tuple[dict[str, float], dict[str, str]]:
    """Portfolio weights by symbol, plus single-asset declarations."""
    holdings: dict[str, Decimal] = {}
    total = Decimal("0")
    for account in _get_broker().accounts():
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
    """Fetch what we can and record why each gap is a gap."""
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
