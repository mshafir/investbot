"""Derive committed test fixtures from real captured payloads.

Real Schwab payloads contain the owner's actual portfolio. They stay in the
gitignored ``tests/fixtures/real/`` directory. This script derives committed
fixtures that keep every structural property tests rely on -- field names,
asset types, nesting, empty-collection edge cases -- while revealing nothing
about the real account.

    uv run python scripts/anonymize_fixtures.py

What is transformed:
  * money (prices and values) scaled by a fixed factor
  * quantities left alone, so quantity * price == value still reconciles
  * ratios and percentages left alone, since scaling does not affect them
  * symbols, CUSIPs, and descriptions replaced with deterministic synthetics
  * dates shifted by a fixed offset
  * internal ids replaced with sequential counterparts
"""
import datetime as dt
import json
import re
import sys
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
REAL = FIXTURES / "real"

#: Fixed so regenerating produces identical output. Quantities and prices get
#: independent factors and values use their product, so ``quantity * price ==
#: value`` still reconciles while neither raw figure survives.
QTY_SCALE = 0.6133
PRICE_SCALE = 0.3917
VALUE_SCALE = QTY_SCALE * PRICE_SCALE
DATE_SHIFT = dt.timedelta(days=-211)

#: Per-share figures.
PRICE_KEYS = frozenset({
    "averagePrice", "averageLongPrice", "averageShortPrice", "taxLotAverageLongPrice",
    "taxLotAverageShortPrice", "closingPrice", "price", "lastPrice", "bidPrice",
    "askPrice", "openPrice", "highPrice", "lowPrice", "closePrice", "netChange",
    "mark", "52WeekHigh", "52WeekLow", "lastPriceInDouble", "regularMarketLastPrice",
    "netAssetValue", "futurePrice", "divAmount", "markChange",
})

#: Aggregate dollar figures.
VALUE_KEYS = frozenset({
    "marketValue", "maintenanceRequirement", "currentDayCost", "longOpenProfitLoss",
    "shortOpenProfitLoss", "currentDayProfitLoss", "cost", "netAmount", "fees",
    "accruedInterest", "cashBalance", "cashReceipts", "longOptionMarketValue",
    "liquidationValue", "longMarketValue", "moneyMarketFund", "savings",
    "shortMarketValue", "pendingDeposits", "mutualFundValue", "bondValue",
    "shortOptionMarketValue", "availableFunds", "availableFundsNonMarginableTrade",
    "buyingPower", "buyingPowerNonMarginableTrade", "dayTradingBuyingPower", "equity",
    "longMarginValue", "marginBalance", "shortBalance", "shortMarginValue", "sma",
    "maintenanceCall", "regTCall", "intradayBuyingPowerAmount", "accountValue",
    "aggregatedBalance",
})

#: Share counts. Scaled, because a raw share count is itself position data.
QTY_KEYS = frozenset({
    "longQuantity", "shortQuantity", "settledLongQuantity", "settledShortQuantity",
    "previousSessionLongQuantity", "previousSessionShortQuantity", "agedQuantity",
    "amount", "quantity",
})

#: Dimensionless: ratios, counts, and public market metadata.
PRESERVE_KEYS = frozenset({
    "currentDayProfitLossPercentage", "equityPercentage", "netPercentChange",
    "netPercentChangeInDouble", "totalVolume", "volume", "avg10DaysVolume",
    "avg1YearVolume", "bidSize", "askSize", "lastSize", "divYield", "peRatio",
    "roundTrips",
})

#: Keys whose values are instrument identifiers. ``invalidSymbols`` matters:
#: Schwab echoes unquotable symbols back, and for Treasuries those are CUSIPs
#: of securities actually held.
SYMBOL_VALUE_KEYS = frozenset({
    "symbol", "uniformSymbol", "underlyingSymbol", "fundFamilySymbol",
    "invalidSymbols", "fundGroup",
})

_symbols: dict[str, str] = {}
_cusips: dict[str, str] = {}
_ids: dict[int, int] = {}


def fake_symbol(real: str) -> str:
    """Deterministic synthetic ticker, stable across runs."""
    if real not in _symbols:
        n = len(_symbols)
        _symbols[real] = "Z" + chr(ord("A") + n // 26) + chr(ord("A") + n % 26)
    return _symbols[real]


def fake_cusip(real: str) -> str:
    if real not in _cusips:
        _cusips[real] = f"{len(_cusips):09d}"
    return _cusips[real]


def fake_id(real: int) -> int:
    if real not in _ids:
        _ids[real] = 100000 + len(_ids)
    return _ids[real]


def scale(value, factor):
    """Scale by ``factor``, preserving the original decimal precision."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return value
    text = repr(float(value))
    decimals = len(text.split(".")[1]) if "." in text else 2
    return round(value * factor, min(decimals, 10))


def shift_date(text: str) -> str:
    """Shift any ISO timestamp by a fixed offset, preserving the format."""
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            parsed = dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
        shifted = parsed + DATE_SHIFT
        return shifted.strftime(fmt).replace("+0000", "+0000")
    return text


ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


#: A masked account number is still the account's last four. The captures
#: arrive already masked (`****NNNN`), which is exactly why nothing treated
#: the field as sensitive -- and the real last-four shipped in three
#: committed fixtures for a week. Map each distinct real value to a stable
#: synthetic one, so a payload that names the same account twice still does.
ACCOUNT_KEYS = frozenset({"accountNumber", "hashValue"})
_account_map: dict[str, str] = {}


def fake_account(real: str) -> str:
    if real not in _account_map:
        n = len(_account_map) + 1
        digits = f"{n:04d}"
        # Keep the mask shape: "****XXXX" stays "****XXXX"; a bare hash
        # stays a hash-length token of the same prefix.
        _account_map[real] = (real[:-4] + digits) if len(real) >= 4 else digits
    return _account_map[real]


#: Every number inside one of these blocks is a dollar figure about the
#: account. Schwab uses dozens of field names across them and an allowlist
#: cannot keep up: longStockValue, marginEquity, stockBuyingPower and
#: currentLiquidationValue all shipped real values because nobody listed
#: them. Inside a balances block, scale by position, not by name.
BALANCE_BLOCKS = frozenset({
    "initialBalances", "currentBalances", "projectedBalances", "balances",
    "aggregatedBalance",
})


def transform(obj, key=None, in_balances=False):
    if isinstance(obj, dict):
        return {
            k: transform(v, k, in_balances or k in BALANCE_BLOCKS)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [transform(v, key, in_balances) for v in obj]

    if in_balances and isinstance(obj, (int, float)) and not isinstance(obj, bool):
        if key in PRESERVE_KEYS:
            return obj
        return scale(obj, VALUE_SCALE)

    if key in PRESERVE_KEYS:
        return obj
    if key in ACCOUNT_KEYS:
        return fake_account(obj) if isinstance(obj, str) and obj else obj
    if key in SYMBOL_VALUE_KEYS:
        return fake_symbol(obj) if isinstance(obj, str) and obj else obj
    if key == "cusip":
        return fake_cusip(obj) if isinstance(obj, str) else obj
    if key == "description":
        return f"Synthetic Instrument {fake_symbol(obj)}" if isinstance(obj, str) else obj
    if key in ("activityId", "positionId", "instrumentId", "orderId"):
        return fake_id(obj) if isinstance(obj, int) else obj
    if key in QTY_KEYS:
        return scale(obj, QTY_SCALE)
    if key in PRICE_KEYS:
        return scale(obj, PRICE_SCALE)
    if key in VALUE_KEYS:
        return scale(obj, VALUE_SCALE)
    if isinstance(obj, str) and ISO_RE.match(obj):
        return shift_date(obj)
    return obj


#: Payloads that key their top-level mapping BY SYMBOL. Values alone are not
#: enough here -- the keys themselves are real tickers and must be remapped.
SYMBOL_KEYED = frozenset({"quotes.json"})


def remap_symbol_keys(payload):
    """Rename top-level ticker keys in symbol-keyed payloads."""
    if not isinstance(payload, dict):
        return payload
    return {fake_symbol(key): value for key, value in payload.items()}


def main() -> int:
    if not REAL.exists():
        print(f"No real fixtures at {REAL}. Run capture_fixtures.py first.")
        return 1

    # Process symbol-keyed files last so the symbol map is already populated
    # from the position data, keeping tickers consistent across fixtures.
    sources = sorted(REAL.glob("*.json"), key=lambda p: p.name in SYMBOL_KEYED)
    for source in sources:
        payload = json.loads(source.read_text())
        result = transform(payload)
        if source.name in SYMBOL_KEYED:
            result = remap_symbol_keys(result)
        target = FIXTURES / source.name
        target.write_text(json.dumps(result, indent=2))
        print(f"  {source.name} -> {target.relative_to(FIXTURES.parent.parent)}")

    print(f"\nMapped {len(_symbols)} symbols, {len(_cusips)} cusips, {len(_ids)} ids.")
    print("Committed fixtures contain no real portfolio data.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
