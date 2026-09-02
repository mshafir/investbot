"""The risk gate: a pure, exhaustively tested brake on proposed orders.

Nothing in v1 calls this. It exists first so that when order placement is
added it cannot be added without a tested gate already in front of it.

Every ambiguous case fails closed.
"""
import tomllib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

#: Schwab's real assetType values. Note ETFs report as COLLECTIVE_INVESTMENT
#: and bonds as FIXED_INCOME -- there is no "ETF" asset type on the wire.
KNOWN_ASSET_TYPES = frozenset({
    "EQUITY", "COLLECTIVE_INVESTMENT", "MUTUAL_FUND", "FIXED_INCOME",
    "OPTION", "CASH_EQUIVALENT", "CURRENCY", "INDEX",
})

SHORT_SIDES = frozenset({"SELL_SHORT", "BUY_TO_COVER"})
KNOWN_SIDES = frozenset({"BUY", "SELL"}) | SHORT_SIDES

ZERO = Decimal("0")


@dataclass(frozen=True)
class ProposedOrder:
    symbol: str
    side: str
    quantity: Decimal
    estimated_price: Decimal
    asset_type: str = "EQUITY"
    #: Optional explicit limit price from the orders file. None means price
    #: it marketable. Validated against the live book in orders.checked_limit.
    limit: Decimal | None = None

    @property
    def estimated_value(self) -> Decimal:
        return self.quantity * self.estimated_price


@dataclass(frozen=True)
class RiskLimits:
    allowed_symbols: frozenset[str]
    allowed_asset_types: frozenset[str]
    max_order_value: Decimal
    max_position_pct: Decimal
    max_orders_per_day: int
    allow_options: bool
    allow_margin: bool
    allow_short: bool
    #: Master switch. One of the two independent flags required to place an
    #: order; the other is passed at the call site. Defaults false everywhere.
    execution_enabled: bool = False
    #: Refuse any symbol whose bid/ask spread exceeds this, in basis points.
    max_spread_bp: int = 25
    #: Refuse a quote older than this, in seconds. Beside max_spread_bp on
    #: purpose: the two quote guards were split between code and config once,
    #: and the one in code was the one that was miscalibrated.
    max_quote_age_s: int = 600


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reasons: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return self.allowed


class RiskGate:
    """Evaluates a proposed order against declared limits."""

    def __init__(self, limits: RiskLimits):
        self._limits = limits

    def evaluate(
        self,
        order: ProposedOrder,
        *,
        portfolio_value: Decimal,
        existing_position_value: Decimal,
        orders_today: int,
    ) -> Decision:
        """Return a Decision listing every violated limit, not just the first."""
        limits = self._limits
        reasons: list[str] = []

        if order.quantity <= ZERO:
            reasons.append(f"quantity must be positive, got {order.quantity}")

        if portfolio_value <= ZERO:
            reasons.append("portfolio value is zero or unknown; cannot size the order")

        if order.symbol not in limits.allowed_symbols:
            reasons.append(f"{order.symbol} is not on the allowlist")

        if order.asset_type not in KNOWN_ASSET_TYPES:
            reasons.append(f"unrecognized asset type {order.asset_type}")
        elif order.asset_type not in limits.allowed_asset_types:
            reasons.append(f"asset type {order.asset_type} is not permitted")
        elif order.asset_type == "OPTION" and not limits.allow_options:
            reasons.append("options trading is disabled")

        if order.side not in KNOWN_SIDES:
            reasons.append(f"unrecognized order side {order.side}")
        elif order.side in SHORT_SIDES and not limits.allow_short:
            reasons.append("short selling is disabled")

        if order.estimated_value > limits.max_order_value:
            reasons.append(
                f"order value {order.estimated_value} exceeds cap {limits.max_order_value}"
            )

        if portfolio_value > ZERO:
            resulting = existing_position_value + order.estimated_value
            resulting_pct = resulting / portfolio_value
            if resulting_pct > limits.max_position_pct:
                reasons.append(
                    f"resulting position {resulting_pct:.4f} exceeds "
                    f"max position fraction {limits.max_position_pct}"
                )

        if orders_today >= limits.max_orders_per_day:
            reasons.append(
                f"daily order cap reached ({orders_today}/{limits.max_orders_per_day})"
            )

        return Decision(allowed=not reasons, reasons=tuple(reasons))


def load_limits(path: Path) -> RiskLimits:
    """Load limits from TOML. Money values are strings so they stay exact."""
    data = tomllib.loads(Path(path).read_text())
    return RiskLimits(
        allowed_symbols=frozenset(data.get("allowed_symbols", [])),
        allowed_asset_types=frozenset(data.get("allowed_asset_types", [])),
        max_order_value=Decimal(str(data["max_order_value"])),
        max_position_pct=Decimal(str(data["max_position_pct"])),
        max_orders_per_day=int(data["max_orders_per_day"]),
        allow_options=bool(data.get("allow_options", False)),
        allow_margin=bool(data.get("allow_margin", False)),
        allow_short=bool(data.get("allow_short", False)),
        execution_enabled=bool(data.get("execution_enabled", False)),
        max_spread_bp=int(data.get("max_spread_bp", 25)),
        max_quote_age_s=int(data.get("max_quote_age_s", 600)),
    )
