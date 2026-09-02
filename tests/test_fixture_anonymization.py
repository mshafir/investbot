"""Verify committed fixtures leak nothing from the real captured payloads.

Skipped on a fresh clone, where tests/fixtures/real/ does not exist. It runs
for whoever captured the data -- exactly the person who can leak it.
"""
import json
import re
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
REAL = FIXTURES / "real"

pytestmark = pytest.mark.skipif(
    not REAL.exists(), reason="no real fixtures present (fresh clone)"
)


#: Fields whose values identify a real instrument or a real position size.
IDENTIFYING_KEYS = frozenset({
    "symbol", "uniformSymbol", "underlyingSymbol", "fundFamilySymbol",
    "invalidSymbols", "fundGroup", "cusip", "description",
    "longQuantity", "shortQuantity", "settledLongQuantity", "settledShortQuantity",
    "previousSessionLongQuantity", "previousSessionShortQuantity", "amount",
    "quantity", "marketValue", "liquidationValue", "cashBalance", "equity",
    "averagePrice", "netAmount", "cost", "price", "closingPrice", "buyingPower",
    "longMarketValue", "accountValue", "currentDayProfitLoss", "longOpenProfitLoss",
    # A masked number is still the last four. Missed until 2026-09-02.
    "accountNumber", "hashValue",
})


BALANCE_BLOCKS = frozenset({
    "initialBalances", "currentBalances", "projectedBalances", "balances",
    "aggregatedBalance",
})


def identifying_values(obj, key=None, acc=None, in_balances=False):
    """Collect values under an identifying field name, and every number
    inside a balances block whatever its name -- six balance fields shipped
    real dollars because the name list did not know them."""
    acc = set() if acc is None else acc
    if isinstance(obj, dict):
        for k, v in obj.items():
            identifying_values(v, k, acc, in_balances or k in BALANCE_BLOCKS)
    elif isinstance(obj, list):
        for item in obj:
            identifying_values(item, key, acc, in_balances)
    elif in_balances and isinstance(obj, (int, float)) and not isinstance(obj, bool):
        if obj not in (0, 0.0):
            acc.add(obj)
    elif key in IDENTIFYING_KEYS and obj not in (None, "", 0, 0.0):
        acc.add(obj)
    return acc


def top_level_keys(payload):
    return set(payload.keys()) if isinstance(payload, dict) else set()


def collect(obj, keys, values):
    """Walk a payload, recording every key and every scalar value."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            keys.add(key)
            collect(value, keys, values)
    elif isinstance(obj, list):
        for item in obj:
            collect(item, keys, values)
    else:
        values.add(obj)


def load(path):
    keys, values = set(), set()
    collect(json.loads(path.read_text()), keys, values)
    return keys, values


FIELD_NAMES = None


def fixture_pairs():
    return [(p, FIXTURES / p.name) for p in sorted(REAL.glob("*.json"))]


@pytest.mark.parametrize("real_path,public_path", fixture_pairs())
def test_no_identifying_value_survives(real_path, public_path):
    """No symbol, CUSIP, share count, or dollar amount may survive verbatim."""
    real = json.loads(real_path.read_text())
    public = json.loads(public_path.read_text())

    leaked = identifying_values(real) & identifying_values(public)
    assert not leaked, f"identifying values leaked: {sorted(map(str, leaked))[:10]}"


@pytest.mark.parametrize("real_path,public_path", fixture_pairs())
def test_no_real_symbol_survives_as_a_dict_key(real_path, public_path):
    """quotes.json keys its top-level mapping by ticker."""
    real = json.loads(real_path.read_text())
    public = json.loads(public_path.read_text())

    leaked = top_level_keys(real) & top_level_keys(public)
    assert not leaked, f"real symbols leaked as keys: {sorted(leaked)}"


@pytest.mark.parametrize("real_path,public_path", fixture_pairs())
def test_structure_is_preserved(real_path, public_path):
    """Anonymization must not change field names -- that is what tests rely on."""
    real_keys, _ = load(real_path)
    pub_keys, _ = load(public_path)
    if real_path.name == "quotes.json":
        pytest.skip("top-level keys are tickers by design")
    missing = real_keys - pub_keys
    assert not missing, f"anonymization dropped fields: {sorted(missing)}"


def test_nport_fixtures_carry_no_portfolio_weights():
    """N-PORT filings are public and committed verbatim. The PRIVATE half
    is the weights -- a fixture pairing real holdings with the real book
    would leak the portfolio through the back door.
    """
    from pathlib import Path

    fixtures = Path(__file__).parent / "fixtures"
    for path in fixtures.glob("nport*.xml"):
        text = path.read_text()
        for private in ("portfolio_weight", "market_value", "liquidation"):
            assert private not in text, f"{path.name} carries portfolio data"
