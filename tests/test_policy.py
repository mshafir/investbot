from decimal import Decimal
from pathlib import Path

import pytest

from investbot.errors import InvestbotError
from investbot.policy import AllocationPolicy, load_policy

EXAMPLE = Path(__file__).parent.parent / "portfolio.example.toml"

# Bare keys must precede any [table] header or TOML absorbs them into it.
MINIMAL = """
cash_equivalents = []
candidates = []
min_order_value = "50"

[classes]
equity = "0.6"
bonds = "0.4"

[symbols]
VTI = "equity"
SUSL = "equity"
BND = "bonds"

[cash_yields]

[accounts]
"1234" = "roth"
"""


def write(tmp_path, body: str) -> Path:
    path = tmp_path / "portfolio.toml"
    path.write_text(body)
    return path


def test_loads_the_committed_example():
    assert isinstance(load_policy(EXAMPLE), AllocationPolicy)


def test_example_targets_sum_to_one():
    policy = load_policy(EXAMPLE)
    assert sum(c.target for c in policy.classes) == Decimal("1")


def test_example_declares_a_yield_for_every_cash_equivalent():
    policy = load_policy(EXAMPLE)
    assert set(policy.cash_equivalents) <= set(policy.cash_yields)


def test_class_lookup(tmp_path):
    policy = load_policy(write(tmp_path, MINIMAL))
    assert policy.class_of("VTI") == "equity"
    assert policy.class_of("BND") == "bonds"
    assert policy.class_of("UNKNOWN") is None


def test_target_lookup(tmp_path):
    assert load_policy(write(tmp_path, MINIMAL)).target_of("equity") == Decimal("0.6")


def test_targets_are_decimal_not_float(tmp_path):
    policy = load_policy(write(tmp_path, MINIMAL))
    assert all(isinstance(c.target, Decimal) for c in policy.classes)


def test_primary_symbol_is_first_listed(tmp_path):
    assert load_policy(write(tmp_path, MINIMAL)).primary_symbol("equity") == "VTI"


def test_symbols_returns_every_mapped_symbol(tmp_path):
    policy = load_policy(write(tmp_path, MINIMAL))
    assert set(policy.symbols()) == {"VTI", "SUSL", "BND"}


def test_targets_not_summing_to_one_is_refused(tmp_path):
    body = MINIMAL.replace('bonds = "0.4"', 'bonds = "0.3"')
    with pytest.raises(InvestbotError, match="sum"):
        load_policy(write(tmp_path, body))


def test_symbol_mapped_to_undeclared_class_is_refused(tmp_path):
    body = MINIMAL.replace('BND = "bonds"', 'BND = "nonexistent"')
    with pytest.raises(InvestbotError, match="nonexistent"):
        load_policy(write(tmp_path, body))


def test_class_with_no_symbols_is_refused(tmp_path):
    body = MINIMAL.replace('BND = "bonds"', "")
    with pytest.raises(InvestbotError, match="bonds"):
        load_policy(write(tmp_path, body))


def test_registrations_are_keyed_by_last_four(tmp_path):
    assert load_policy(write(tmp_path, MINIMAL)).registrations["1234"] == "roth"


def test_undeclared_account_defaults_to_taxable(tmp_path):
    assert load_policy(write(tmp_path, MINIMAL)).registration_of("9999") == "taxable"


def test_declared_account_returns_its_registration(tmp_path):
    assert load_policy(write(tmp_path, MINIMAL)).registration_of("1234") == "roth"


def test_roth_and_traditional_are_tax_advantaged(tmp_path):
    policy = load_policy(write(tmp_path, MINIMAL))
    assert policy.is_tax_advantaged("1234")
    assert not policy.is_tax_advantaged("9999")


def test_unknown_registration_value_is_refused(tmp_path):
    body = MINIMAL.replace('"1234" = "roth"', '"1234" = "offshore_trust"')
    with pytest.raises(InvestbotError, match="offshore_trust"):
        load_policy(write(tmp_path, body))


def test_cash_equivalent_without_a_declared_yield_is_refused(tmp_path):
    """A flat $1.00 series would silently backtest as zero return."""
    body = MINIMAL.replace("cash_equivalents = []", 'cash_equivalents = ["MMF"]')
    with pytest.raises(InvestbotError, match="yield"):
        load_policy(write(tmp_path, body))


def test_declared_cash_yield_is_loaded(tmp_path):
    body = MINIMAL.replace(
        "cash_equivalents = []", 'cash_equivalents = ["MMF"]'
    ).replace("[cash_yields]", '[cash_yields]\nMMF = "0.04"')
    assert load_policy(write(tmp_path, body)).cash_yields["MMF"] == 0.04


HOLD_ONLY = """
cash_equivalents = []
candidates = []
min_order_value = "50"
hold_only = ["912810QY7"]

[classes]
equity = "0.6"
bonds = "0.4"

[symbols]
VTI = "equity"
TIP = "bonds"
912810QY7 = "bonds"

[cash_yields]

[accounts]
"1234" = "roth"
"""


def test_hold_only_symbols_are_loaded(tmp_path):
    policy = load_policy(write(tmp_path, HOLD_ONLY))
    assert policy.hold_only == frozenset({"912810QY7"})


def test_hold_only_defaults_to_empty(tmp_path):
    assert load_policy(write(tmp_path, MINIMAL)).hold_only == frozenset()


def test_hold_only_symbols_still_belong_to_their_class(tmp_path):
    """Mapping is measurement; hold_only only removes it from allocation."""
    policy = load_policy(write(tmp_path, HOLD_ONLY))
    assert policy.class_of("912810QY7") == "bonds"
    assert "912810QY7" in policy.symbols_in("bonds")


def test_tradable_symbols_in_excludes_hold_only(tmp_path):
    policy = load_policy(write(tmp_path, HOLD_ONLY))
    assert policy.tradable_symbols_in("bonds") == ("TIP",)


def test_a_class_whose_primary_is_hold_only_is_refused(tmp_path):
    """An empty class would otherwise allocate to something untradable."""
    body = HOLD_ONLY.replace('TIP = "bonds"\n912810QY7 = "bonds"',
                             '912810QY7 = "bonds"\nTIP = "bonds"')
    with pytest.raises(InvestbotError, match="hold_only"):
        load_policy(write(tmp_path, body))


def test_a_class_that_is_entirely_hold_only_is_refused(tmp_path):
    body = HOLD_ONLY.replace('hold_only = ["912810QY7"]',
                             'hold_only = ["912810QY7", "TIP"]')
    with pytest.raises(InvestbotError, match="hold_only"):
        load_policy(write(tmp_path, body))


def test_hold_only_symbol_not_in_the_symbol_map_is_refused(tmp_path):
    """A typo here would silently make a real holding untradable."""
    body = HOLD_ONLY.replace('hold_only = ["912810QY7"]',
                             'hold_only = ["NOTHELD"]')
    with pytest.raises(InvestbotError, match="NOTHELD"):
        load_policy(write(tmp_path, body))


def test_the_shipped_portfolio_example_still_loads():
    assert load_policy(EXAMPLE)


def test_single_asset_declarations_are_loaded(tmp_path):
    """GLDM holds gold. No filing needs to tell us that."""
    path = tmp_path / "p.toml"
    path.write_text(
        'cash_equivalents = ["SWVXX"]\n'
        '[cash_yields]\nSWVXX = "0.04"\n'
        '[classes]\nequity = "0.5"\nreal_assets = "0.4"\ncash = "0.1"\n'
        '[symbols]\nVTI = "equity"\nGLDM = "real_assets"\nSWVXX = "cash"\n'
        '[single_asset]\nGLDM = "Gold bullion"\n'
    )
    policy = load_policy(path)
    assert policy.single_asset == {"GLDM": "Gold bullion"}


def test_single_asset_defaults_to_empty(tmp_path):
    path = tmp_path / "p.toml"
    path.write_text('[classes]\nequity = "1.0"\n[symbols]\nVTI = "equity"\n')
    assert load_policy(path).single_asset == {}


def test_single_asset_must_name_a_mapped_symbol(tmp_path):
    """An unmapped declaration is a typo that would silently do nothing."""
    path = tmp_path / "p.toml"
    path.write_text(
        '[classes]\nequity = "1.0"\n[symbols]\nVTI = "equity"\n'
        '[single_asset]\nGLDM = "Gold bullion"\n'
    )
    with pytest.raises(InvestbotError, match="GLDM"):
        load_policy(path)


# --- goals: the soft rules, declared rather than commented -----------------
#
# The translation from `plan` output to orders.toml is done by a person (or
# an agent) applying judgment the code does not have. Goals are what that
# judgment is applied against. They used to live as comments at the top of
# portfolio.toml, which meant nothing could surface them at the moment they
# mattered.

from investbot.policy import Goal  # noqa: E402

BASE = (
    '[classes]\nequity = "1.0"\n'
    '[symbols]\nVTI = "equity"\n'
)


def _policy(tmp_path, extra=""):
    from investbot.policy import load_policy
    path = tmp_path / "portfolio.toml"
    path.write_text(BASE + extra)
    return load_policy(path)


def test_goals_default_to_empty(tmp_path):
    assert _policy(tmp_path).goals == ()


def test_a_goal_is_parsed(tmp_path):
    policy = _policy(tmp_path, '''
[[goals]]
id = "no_small_gains"
statement = "Never realise a gain to correct a drift under 1pp."
rationale = "A sale to fix noise costs real tax for no risk change."
enforced_by = "judgment"
''')
    assert policy.goals == (Goal(
        id="no_small_gains",
        statement="Never realise a gain to correct a drift under 1pp.",
        rationale="A sale to fix noise costs real tax for no risk change.",
        enforced_by="judgment",
    ),)


def test_goal_order_is_preserved(tmp_path):
    policy = _policy(tmp_path, '''
[[goals]]
id = "b"
statement = "second"
[[goals]]
id = "a"
statement = "first"
''')
    assert [g.id for g in policy.goals] == ["b", "a"]


def test_rationale_is_optional_and_enforced_by_defaults_to_judgment(tmp_path):
    goal = _policy(tmp_path, '[[goals]]\nid = "x"\nstatement = "s"\n').goals[0]
    assert goal.rationale == ""
    assert goal.enforced_by == "judgment"


def test_enforced_by_accepts_judgment(tmp_path):
    goal = _policy(tmp_path,
                   '[[goals]]\nid = "x"\nstatement = "s"\nenforced_by = "judgment"\n'
                   ).goals[0]
    assert goal.enforced_by == "judgment"


def test_an_unknown_enforced_by_is_refused(tmp_path):
    """'soft' or 'hard' reads naturally and means nothing to the tooling.
    Two words, exactly, so the graduation path from one to the other is
    a visible edit."""
    with pytest.raises(InvestbotError, match="enforced_by"):
        _policy(tmp_path, '[[goals]]\nid = "x"\nstatement = "s"\nenforced_by = "soft"\n')


def test_a_goal_without_a_statement_is_refused(tmp_path):
    with pytest.raises(InvestbotError, match="statement"):
        _policy(tmp_path, '[[goals]]\nid = "x"\n')


def test_a_goal_without_an_id_is_refused(tmp_path):
    with pytest.raises(InvestbotError, match="id"):
        _policy(tmp_path, '[[goals]]\nstatement = "s"\n')


def test_duplicate_goal_ids_are_refused(tmp_path):
    with pytest.raises(InvestbotError, match="duplicate"):
        _policy(tmp_path,
                '[[goals]]\nid = "x"\nstatement = "a"\n'
                '[[goals]]\nid = "x"\nstatement = "b"\n')


def test_a_code_enforced_goal_must_say_where(tmp_path):
    """'code' is a claim that a test or guard exists. Naming it keeps the
    claim honest and gives the reader somewhere to look."""
    with pytest.raises(InvestbotError, match="enforced_in"):
        _policy(tmp_path,
                '[[goals]]\nid = "x"\nstatement = "s"\nenforced_by = "code"\n')


def test_a_code_enforced_goal_records_where(tmp_path):
    goal = _policy(tmp_path,
                   '[[goals]]\nid = "x"\nstatement = "s"\n'
                   'enforced_by = "code"\nenforced_in = "risk.toml allowed_symbols"\n'
                   ).goals[0]
    assert goal.enforced_in == "risk.toml allowed_symbols"


def test_the_example_policy_declares_goals():
    """The example is what a new user copies. It should show the shape."""
    from investbot.policy import load_policy
    policy = load_policy(Path(__file__).parent.parent / "portfolio.example.toml")
    assert policy.goals, "portfolio.example.toml has no [[goals]]"
    assert all(g.statement for g in policy.goals)
