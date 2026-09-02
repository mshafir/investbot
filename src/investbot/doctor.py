"""`investbot doctor`: validate the private config pair and the state around it.

These are the cross-file invariants that lived in tests marked local_only,
which skip silently for every user but the maintainer. A user's config
needs a validator that runs on their machine, exits non-zero for cron, and
says what to change. Each check is one function so a test can target it.
"""
import datetime as dt
import re
import tomllib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .errors import StaleLedgerError
from .orderfile import parse_orders

#: The example risk.toml ships this cap; a real allowlist with the example
#: cap means the file was copied and never read.
EXAMPLE_MAX_ORDER_VALUE = Decimal("5000")

#: A comment such as "off the allowlist until 2026-09-24 (wash sale)".
_UNTIL = re.compile(r"\buntil\s+(\d{4}-\d{2}-\d{2})")

TOKEN_WARN_WITHIN = dt.timedelta(hours=24)


@dataclass(frozen=True)
class Finding:
    #: "ok" | "warn" | "fail"
    level: str
    check: str
    message: str


def _ok(check: str, message: str) -> Finding:
    return Finding("ok", check, message)


def check_allowlist_in_policy(policy, limits) -> Finding:
    """A symbol the policy does not map has no class, so the rebalancer can
    never size a trade for it. Its presence means the two files drifted."""
    stray = sorted(limits.allowed_symbols - set(policy.symbols()))
    if stray:
        return Finding("fail", "allowlist_in_policy",
                       f"risk.toml allows {', '.join(stray)} but portfolio.toml maps no "
                       "class for them; add them to [symbols] or drop them from the allowlist")
    return _ok("allowlist_in_policy", "every allowed symbol is mapped to a class")


def check_no_hold_only_on_allowlist(policy, limits) -> Finding:
    """hold_only symbols are counted toward a class weight and never traded;
    a Treasury CUSIP has no quote in any source, so an order to it cannot
    even be priced."""
    both = sorted(limits.allowed_symbols & set(policy.hold_only))
    if both:
        return Finding("fail", "no_hold_only_on_allowlist",
                       f"{', '.join(both)} are hold_only in portfolio.toml and on the "
                       "risk.toml allowlist; a hold_only symbol is never traded")
    return _ok("no_hold_only_on_allowlist", "no hold_only symbol is tradable")


def check_position_cap_clears_largest_class(policy, limits) -> Finding:
    """max_position_pct is a fat-finger brake, not an allocation policy. A
    class expressed mostly through one fund makes that fund a position
    roughly the size of the class, so a cap below the largest class target
    refuses every buy into the biggest sleeve."""
    largest = max(policy.target_of(c) for c in policy.class_names())
    if limits.max_position_pct < largest:
        return Finding("fail", "position_cap_clears_largest_class",
                       f"max_position_pct {limits.max_position_pct} is below the largest "
                       f"class target {largest}; every buy into that class would be refused")
    return _ok("position_cap_clears_largest_class",
               f"max_position_pct {limits.max_position_pct} clears the largest target {largest}")


def check_order_cap_not_example_default(limits) -> Finding:
    if limits.max_order_value == EXAMPLE_MAX_ORDER_VALUE and limits.allowed_symbols:
        return Finding("warn", "order_cap_not_example_default",
                       f"max_order_value is still the example's {EXAMPLE_MAX_ORDER_VALUE}; "
                       "set it above your largest intended order or orders will split")
    return _ok("order_cap_not_example_default", f"max_order_value {limits.max_order_value}")


def check_code_goals_name_their_enforcement(policy) -> Finding:
    """The loader already refuses this; the check exists for a hand-edited
    or programmatically built policy that skipped it."""
    unnamed = [g.id for g in policy.goals if g.enforced_by == "code" and not g.enforced_in]
    if unnamed:
        return Finding("fail", "code_goals_name_their_enforcement",
                       f"goal(s) {', '.join(unnamed)} claim enforced_by = \"code\" but name "
                       "no test or guard in enforced_in")
    return _ok("code_goals_name_their_enforcement",
               f"{len(policy.goals)} goal(s); every code-enforced one names its guard")


def check_expired_quarantines(risk_text: str, *, today: dt.date) -> Finding:
    """risk.toml comments record why a held symbol is absent -- usually a
    wash-sale window with its clear date. A date that has passed is a symbol
    that could be re-added and was not."""
    expired = []
    for number, line in enumerate(risk_text.splitlines(), 1):
        if "#" not in line:
            continue
        for raw in _UNTIL.findall(line.split("#", 1)[1]):
            try:
                when = dt.date.fromisoformat(raw)
            except ValueError:
                continue
            if when < today:
                expired.append(f"line {number}: until {raw}")
    if expired:
        return Finding("warn", "expired_quarantines",
                       "risk.toml comments name dates that have passed: "
                       + "; ".join(expired) + " -- re-add the symbol or update the note")
    return _ok("expired_quarantines", "no quarantine note has expired")


def check_token_life(broker) -> Finding:
    if broker is None:
        return Finding("warn", "token_life",
                       "not authorised; run `investbot auth` (offline checks still ran)")
    status = broker.token_status()
    if status.is_expired:
        return Finding("fail", "token_life", f"credential expired {status.expires_at.isoformat()}; "
                       "run `investbot auth`")
    if status.remaining <= TOKEN_WARN_WITHIN:
        return Finding("warn", "token_life", f"credential {status.describe()}")
    return _ok("token_life", f"credential {status.describe()}")


def check_positions_export_age(ledger) -> Finding:
    if ledger is None:
        return _ok("positions_export_age", "no ledger yet; nothing to be stale")
    try:
        ledger.assert_fresh()
    except StaleLedgerError as exc:
        return Finding("fail", "positions_export_age", str(exc))
    as_of = ledger.positions_as_of()
    return _ok("positions_export_age",
               f"positions export {as_of.isoformat() if as_of else 'absent'} is not behind any fill")


def check_armed_with_pending_orders(limits, orders_path: Path) -> Finding:
    """execution_enabled plus a populated orders.toml is a loaded file: one
    --live away from placing. Worth a warning every time doctor runs."""
    orders_path = Path(orders_path)
    if not orders_path.exists():
        return _ok("armed_with_pending_orders", f"{orders_path} absent")
    try:
        pending = parse_orders(orders_path.read_text())
    except (ValueError, tomllib.TOMLDecodeError) as exc:
        return Finding("fail", "armed_with_pending_orders",
                       f"{orders_path} does not parse: {exc}")
    if limits.execution_enabled and pending:
        return Finding("warn", "armed_with_pending_orders",
                       f"execution_enabled is true and {orders_path} holds "
                       f"{len(pending)} order(s): `place --live` would send them")
    return _ok("armed_with_pending_orders",
               f"{len(pending)} pending order(s); execution_enabled={limits.execution_enabled}")


def check_unsettled_placements(ledger) -> Finding:
    if ledger is None:
        return _ok("unsettled_placements", "no ledger yet")
    open_ = ledger.unsettled_placements()
    if open_:
        listed = ", ".join(f"{p.symbol} {p.side} (order {p.order_id}, {p.placed_at.date()})"
                           for p in open_)
        return Finding("warn", "unsettled_placements",
                       f"{len(open_)} placement(s) not yet settled: {listed}; run investbot sync")
    return _ok("unsettled_placements", "every recorded placement is settled")


def run_checks(*, policy, limits, ledger, broker, orders_path: Path, today: dt.date,
               risk_text: str = "") -> list[Finding]:
    """Every check, in the order a person would fix them."""
    return [
        check_allowlist_in_policy(policy, limits),
        check_no_hold_only_on_allowlist(policy, limits),
        check_position_cap_clears_largest_class(policy, limits),
        check_order_cap_not_example_default(limits),
        check_code_goals_name_their_enforcement(policy),
        check_expired_quarantines(risk_text, today=today),
        check_token_life(broker),
        check_positions_export_age(ledger),
        check_armed_with_pending_orders(limits, orders_path),
        check_unsettled_placements(ledger),
    ]
