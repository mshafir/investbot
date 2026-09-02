"""Asset-class allocation policy, loaded from portfolio.toml.

Targets are strings in TOML so they parse to exact Decimals. Validation is
strict: a policy that cannot be executed is refused at load time rather than
producing surprising trades later.
"""
import tomllib
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .errors import InvestbotError

#: Tax registrations we understand. Anything else is a typo we refuse.
REGISTRATIONS = frozenset({"taxable", "roth", "traditional_ira"})

#: Registrations where selling realizes no taxable gain.
TAX_ADVANTAGED = frozenset({"roth", "traditional_ira"})

DEFAULT_REGISTRATION = "taxable"


@dataclass(frozen=True)
class AssetClass:
    name: str
    target: Decimal
    #: Ordered. The first entry is the primary, used when the class is empty.
    symbols: tuple[str, ...]


#: How a goal is enforced. "judgment" means a person or agent applies it
#: when translating a plan into orders; "code" means a test or guard does.
ENFORCEMENT = frozenset({"judgment", "code"})


@dataclass(frozen=True)
class Goal:
    """A standing intention the portfolio is run against.

    Goals are the SOFT rules: the judgment applied when `plan` output is
    translated into an orders file by hand. Declaring them here rather than
    in comments lets `investbot plan` put them in front of whoever is doing
    the translating, at the moment it matters.

    A goal may graduate from judgment to code. When it does, `enforced_in`
    names the test or guard, so the claim can be checked.
    """

    id: str
    statement: str
    rationale: str = ""
    enforced_by: str = "judgment"
    enforced_in: str = ""


@dataclass(frozen=True)
class AllocationPolicy:
    classes: tuple[AssetClass, ...]
    registrations: dict[str, str]
    cash_equivalents: frozenset[str]
    #: symbol -> annual yield, for cash equivalents that have no price series.
    cash_yields: dict[str, float]
    candidates: tuple[str, ...]
    min_order_value: Decimal
    #: Held for measurement but never traded -- e.g. Treasury CUSIPs, which
    #: have no quote and no price history in any source. They count toward
    #: class weight; they are excluded from within-class trade allocation.
    #: Defaults to empty so a policy without the key behaves as before.
    hold_only: frozenset[str] = frozenset()
    #: Symbols whose holding is known by construction rather than by filing:
    #: GLDM is gold, FXF is Swiss francs. Commodity and currency trusts are
    #: not registered investment companies and file no N-PORT, but their
    #: contents are not unknown. Maps symbol -> what it holds.
    single_asset: dict[str, str] = field(default_factory=dict)
    #: The soft rules, in declaration order. See Goal.
    goals: tuple[Goal, ...] = ()

    def class_of(self, symbol: str) -> str | None:
        for asset_class in self.classes:
            if symbol in asset_class.symbols:
                return asset_class.name
        return None

    def target_of(self, class_name: str) -> Decimal:
        for asset_class in self.classes:
            if asset_class.name == class_name:
                return asset_class.target
        raise InvestbotError(f"No such asset class: {class_name}")

    def symbols_in(self, class_name: str) -> tuple[str, ...]:
        for asset_class in self.classes:
            if asset_class.name == class_name:
                return asset_class.symbols
        raise InvestbotError(f"No such asset class: {class_name}")

    def tradable_symbols_in(self, class_name: str) -> tuple[str, ...]:
        """Class members eligible to receive trades. Excludes hold_only."""
        return tuple(
            s for s in self.symbols_in(class_name) if s not in self.hold_only
        )

    def primary_symbol(self, class_name: str) -> str:
        """The symbol an empty class buys into. Never a hold_only symbol."""
        return self.tradable_symbols_in(class_name)[0]

    def symbols(self) -> tuple[str, ...]:
        return tuple(s for c in self.classes for s in c.symbols)

    def class_names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.classes)

    def cash_class(self) -> str | None:
        """The class expressed entirely in cash equivalents, if one exists.

        Settled cash belongs here. Without it, cash sits in no class at all and
        every class reads underweight, which inverts the drift signal.
        """
        for asset_class in self.classes:
            if asset_class.symbols and all(
                s in self.cash_equivalents for s in asset_class.symbols
            ):
                return asset_class.name
        return None

    def registration_of(self, account_last_four: str) -> str:
        return self.registrations.get(account_last_four, DEFAULT_REGISTRATION)

    def is_tax_advantaged(self, account_last_four: str) -> bool:
        return self.registration_of(account_last_four) in TAX_ADVANTAGED


def _load_goals(raw: list) -> tuple[Goal, ...]:
    """Parse [[goals]]. Strict: a goal that cannot be applied is refused."""
    goals: list[Goal] = []
    seen: set[str] = set()
    for i, table in enumerate(raw, start=1):
        gid = table.get("id")
        if not gid or not isinstance(gid, str):
            raise InvestbotError(f"goals[{i}]: id is required.")
        if gid in seen:
            raise InvestbotError(f"goals: duplicate id {gid!r}.")
        seen.add(gid)
        statement = table.get("statement")
        if not statement or not isinstance(statement, str):
            raise InvestbotError(f"goal {gid!r}: statement is required.")
        enforced_by = table.get("enforced_by", "judgment")
        if enforced_by not in ENFORCEMENT:
            raise InvestbotError(
                f"goal {gid!r}: enforced_by must be one of "
                f"{sorted(ENFORCEMENT)}, got {enforced_by!r}."
            )
        enforced_in = table.get("enforced_in", "")
        if enforced_by == "code" and not enforced_in:
            raise InvestbotError(
                f"goal {gid!r}: enforced_by = \"code\" is a claim that a test "
                "or guard exists. Name it in enforced_in."
            )
        goals.append(Goal(
            id=gid, statement=statement,
            rationale=table.get("rationale", ""),
            enforced_by=enforced_by, enforced_in=enforced_in,
        ))
    return tuple(goals)


def load_policy(path: Path) -> AllocationPolicy:
    """Load and validate a policy. Refuses anything unexecutable."""
    data = tomllib.loads(Path(path).read_text())

    targets = data.get("classes", {})
    if not targets:
        raise InvestbotError("Policy declares no asset classes.")

    symbol_map = data.get("symbols", {})
    unknown = {c for c in symbol_map.values() if c not in targets}
    if unknown:
        raise InvestbotError(f"Symbols mapped to undeclared classes: {sorted(unknown)}")

    classes = []
    for name, target in targets.items():
        members = tuple(s for s, c in symbol_map.items() if c == name)
        if not members:
            raise InvestbotError(
                f"Class '{name}' has a target but no symbols to express it."
            )
        classes.append(
            AssetClass(name=name, target=Decimal(str(target)), symbols=members)
        )

    total = sum((c.target for c in classes), Decimal("0"))
    if total != Decimal("1"):
        raise InvestbotError(f"Class targets must sum to 1, got {total}.")

    hold_only = frozenset(data.get("hold_only", []))
    unmapped_hold_only = hold_only - set(symbol_map)
    if unmapped_hold_only:
        raise InvestbotError(
            f"hold_only names symbols not in the symbol map: "
            f"{sorted(unmapped_hold_only)}"
        )

    for asset_class in classes:
        tradable = [s for s in asset_class.symbols if s not in hold_only]
        if not tradable:
            raise InvestbotError(
                f"Class '{asset_class.name}' is entirely hold_only; it has no "
                "symbol that could ever be traded."
            )
        if asset_class.symbols[0] in hold_only:
            raise InvestbotError(
                f"Class '{asset_class.name}' lists a hold_only symbol first. "
                "The first symbol is the primary, used when the class is empty, "
                f"so it must be tradable. Put {tradable[0]} first."
            )

    goals = _load_goals(data.get("goals", []))

    single_asset = {str(k): str(v) for k, v in data.get("single_asset", {}).items()}
    unmapped_single = set(single_asset) - set(symbol_map)
    if unmapped_single:
        raise InvestbotError(
            f"single_asset names symbols not in the symbol map: "
            f"{sorted(unmapped_single)}"
        )

    registrations = {str(k): str(v) for k, v in data.get("accounts", {}).items()}
    bad = {v for v in registrations.values() if v not in REGISTRATIONS}
    if bad:
        raise InvestbotError(f"Unknown tax registrations: {sorted(bad)}")

    cash_equivalents = frozenset(data.get("cash_equivalents", []))
    cash_yields = {k: float(v) for k, v in data.get("cash_yields", {}).items()}

    # A cash equivalent with no declared yield would silently backtest as a
    # flat $1.00 series -- exactly the bug this mechanism exists to prevent.
    undeclared = cash_equivalents - set(cash_yields)
    if undeclared:
        raise InvestbotError(
            f"Cash equivalents without a declared yield: {sorted(undeclared)}. "
            "Their return is entirely distributions and cannot be inferred."
        )

    return AllocationPolicy(
        classes=tuple(classes),
        registrations=registrations,
        cash_equivalents=cash_equivalents,
        hold_only=hold_only,
        single_asset=single_asset,
        cash_yields=cash_yields,
        candidates=tuple(data.get("candidates", [])),
        min_order_value=Decimal(str(data.get("min_order_value", "50"))),
        goals=goals,
    )
