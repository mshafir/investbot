from decimal import Decimal
from types import SimpleNamespace

from typer.testing import CliRunner

from investbot import cli
from investbot.models import Account, Balances, Instrument, Position
from investbot.funds import FundProfile
from investbot.policy import AllocationPolicy, AssetClass

runner = CliRunner()

POLICY = AllocationPolicy(
    classes=(
        AssetClass("equity", Decimal("0.6"), ("VTI",)),
        AssetClass("bonds", Decimal("0.4"), ("BND",)),
    ),
    registrations={"6789": "roth"},
    cash_equivalents=frozenset(),
    cash_yields={},
    candidates=("VTI", "BND"),
    min_order_value=Decimal("50"),
)


def account():
    return Account(
        account_number="123456789",
        account_type="MARGIN",
        balances=Balances(cashBalance=Decimal("0"), liquidationValue=Decimal("1000")),
        positions=[
            Position(
                instrument=Instrument(symbol="VTI", assetType="COLLECTIVE_INVESTMENT"),
                longQuantity=Decimal("100"), shortQuantity=Decimal("0"),
                averagePrice=Decimal("10"), marketValue=Decimal("1000"),
                currentDayProfitLoss=Decimal("0"), longOpenProfitLoss=Decimal("0"),
            )
        ],
    )


def patch(monkeypatch, accounts=None):
    fake = SimpleNamespace(
        get_accounts=lambda: accounts if accounts is not None else [account()],
        get_quotes=lambda s: [],
    )
    monkeypatch.setattr(cli, "load_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(cli.InvestbotClient, "from_settings", staticmethod(lambda s: fake))
    monkeypatch.setattr(cli, "load_policy", lambda p: POLICY)


def test_drift_reports_each_class(monkeypatch):
    patch(monkeypatch)
    result = runner.invoke(cli.app, ["drift"])
    assert result.exit_code == 0
    assert "equity" in result.stdout and "bonds" in result.stdout


def test_drift_shows_the_overweight_class_as_positive(monkeypatch):
    """100% in equity against a 60% target is +40 points."""
    patch(monkeypatch)
    assert "+40.0" in runner.invoke(cli.app, ["drift"]).stdout


def test_drift_redacts_the_account_number(monkeypatch):
    patch(monkeypatch)
    assert "123456789" not in runner.invoke(cli.app, ["drift"]).stdout


def test_drift_skips_empty_accounts(monkeypatch):
    empty = Account(account_number="1", account_type="CASH",
                    balances=Balances(), positions=[])
    patch(monkeypatch, accounts=[empty])
    result = runner.invoke(cli.app, ["drift"])
    assert result.exit_code == 0


def test_missing_policy_file_gives_an_actionable_message(monkeypatch):
    fake = SimpleNamespace(get_accounts=lambda: [account()], get_quotes=lambda s: [])
    monkeypatch.setattr(cli, "load_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(cli.InvestbotClient, "from_settings", staticmethod(lambda s: fake))

    def missing(path):
        raise FileNotFoundError(path)

    monkeypatch.setattr(cli, "load_policy", missing)
    result = runner.invoke(cli.app, ["drift"])
    assert result.exit_code == 1
    assert "portfolio.example.toml" in result.stdout


def test_expenses_prints_the_fossil_caveat_with_the_number(monkeypatch):
    """A bare percentage in output reads as measured fossil exposure."""
    patch(monkeypatch)
    monkeypatch.setattr(
        cli, "profiles",
        lambda syms, **kw: [FundProfile("VTI", 0.03, "Large Blend",
                                        {"energy": 0.021}, 0.021)],
    )
    result = runner.invoke(cli.app, ["expenses"])
    assert result.exit_code == 0
    assert "2.10%" in result.stdout          # the number is shown
    assert "PROXY" in result.stdout          # and so is the caveat
    assert "utilities" in result.stdout
    assert "reserves" in result.stdout


def test_expenses_shows_unknown_expense_as_na_not_zero(monkeypatch):
    patch(monkeypatch)
    monkeypatch.setattr(
        cli, "profiles",
        lambda syms, **kw: [FundProfile("VTI", None, "Money Market", {}, None)],
    )
    result = runner.invoke(cli.app, ["expenses"])
    assert "n/a" in result.stdout
    assert "0.00%" not in result.stdout


def test_substitutes_prints_the_fossil_caveat(monkeypatch):
    from investbot.substitutes import Substitute

    patch(monkeypatch)
    monkeypatch.setattr(cli, "profiles", lambda syms, **kw: [])
    monkeypatch.setattr(cli, "fetch_adjusted_closes", lambda syms, **kw: None)
    # substitutes resolves fund holdings from EDGAR; the offline suite must
    # never reach the network.
    monkeypatch.setattr(cli.lookthrough, "_resolve_holdings", lambda syms: ({}, {}))
    monkeypatch.setattr(
        cli, "find_substitutes",
        lambda *a, **kw: [Substitute("BND", 0.95, -0.85, -0.01, 85.0,
                                     "free to execute in a roth account: "
                                     "no taxable gain, no wash sale")],
    )
    result = runner.invoke(cli.app, ["substitutes", "VTI"])
    assert result.exit_code == 0
    assert "PROXY" in result.stdout
    assert "no taxable gain" in result.stdout


def test_substitutes_reports_none_found_without_crashing(monkeypatch):
    patch(monkeypatch)
    monkeypatch.setattr(cli, "profiles", lambda syms, **kw: [])
    monkeypatch.setattr(cli, "fetch_adjusted_closes", lambda syms, **kw: None)
    # substitutes resolves fund holdings from EDGAR; the offline suite must
    # never reach the network.
    monkeypatch.setattr(cli.lookthrough, "_resolve_holdings", lambda syms: ({}, {}))
    monkeypatch.setattr(cli, "find_substitutes", lambda *a, **kw: [])
    result = runner.invoke(cli.app, ["substitutes", "VTI"])
    assert result.exit_code == 0
    assert "No cheaper" in result.stdout


def _two_position_account():
    return Account(
        account_number="123456789", account_type="MARGIN",
        balances=Balances(cashBalance=Decimal("0"),
                          liquidationValue=Decimal("2000")),
        positions=[
            Position(
                instrument=Instrument(symbol="VTI", assetType="COLLECTIVE_INVESTMENT"),
                longQuantity=Decimal("100"), shortQuantity=Decimal("0"),
                averagePrice=Decimal("10"), marketValue=Decimal("1000"),
                currentDayProfitLoss=Decimal("0"), longOpenProfitLoss=Decimal("0")),
            Position(
                instrument=Instrument(symbol="BND", assetType="COLLECTIVE_INVESTMENT"),
                longQuantity=Decimal("100"), shortQuantity=Decimal("0"),
                averagePrice=Decimal("10"), marketValue=Decimal("1000"),
                currentDayProfitLoss=Decimal("0"), longOpenProfitLoss=Decimal("0")),
        ],
    )


def test_sector_exposure_reports_sectors(monkeypatch):
    patch(monkeypatch, accounts=[_two_position_account()])
    monkeypatch.setattr(cli, "profiles", lambda syms, **kw: [
        FundProfile("VTI", 0.03, "Large Blend",
                    {"technology": 0.30, "energy": 0.04}, 0.04),
        FundProfile("BND", 0.03, "Bond", {}, None),
    ])
    result = runner.invoke(cli.app, ["sector-exposure"])
    assert result.exit_code == 0
    assert "technology" in result.stdout
    assert "15.0" in result.stdout          # 30% of the half that is VTI


def test_sector_exposure_states_its_coverage(monkeypatch):
    """A sector number without coverage silently describes part of a portfolio."""
    patch(monkeypatch, accounts=[_two_position_account()])
    monkeypatch.setattr(cli, "profiles", lambda syms, **kw: [
        FundProfile("VTI", 0.03, "Large Blend", {"technology": 0.30}, None),
        FundProfile("BND", 0.03, "Bond", {}, None),
    ])
    result = runner.invoke(cli.app, ["sector-exposure"])
    assert "50" in result.stdout
    assert "BND" in result.stdout            # named as uncovered


def test_sector_exposure_carries_the_proxy_caveat(monkeypatch):
    patch(monkeypatch, accounts=[_two_position_account()])
    monkeypatch.setattr(cli, "profiles", lambda syms, **kw: [
        FundProfile("VTI", 0.03, "Large Blend", {"energy": 0.04}, 0.04),
        FundProfile("BND", 0.03, "Bond", {}, None),
    ])
    assert "PROXY" in runner.invoke(cli.app, ["sector-exposure"]).stdout


def test_sector_exposure_handles_an_empty_portfolio(monkeypatch):
    empty = Account(account_number="1", account_type="CASH",
                    balances=Balances(), positions=[])
    patch(monkeypatch, accounts=[empty])
    monkeypatch.setattr(cli, "profiles", lambda syms, **kw: [])
    assert runner.invoke(cli.app, ["sector-exposure"]).exit_code == 0


def test_substitutes_never_asks_yahoo_for_hold_only_symbols(monkeypatch):
    """Treasury CUSIPs are unquotable everywhere, and hold_only symbols are
    never traded, so they are not substitution candidates. Sending them
    crashed the command."""
    policy = AllocationPolicy(
        classes=(
            AssetClass("equity", Decimal("0.6"), ("VTI",)),
            AssetClass("bonds", Decimal("0.4"), ("BND", "912810QY7")),
        ),
        registrations={"6789": "roth"},
        cash_equivalents=frozenset({"SWVXX"}), cash_yields={"SWVXX": 0.03},
        candidates=("VTI", "BND"), min_order_value=Decimal("50"),
        hold_only=frozenset({"912810QY7"}),
    )
    asked = {}

    def fake_closes(universe, **kw):
        asked["universe"] = list(universe)
        raise RuntimeError("stop here")

    monkeypatch.setattr(cli, "_load_policy", lambda p: policy)
    monkeypatch.setattr(cli, "_client", lambda: SimpleNamespace(
        get_accounts=lambda: [account()]))
    monkeypatch.setattr(cli, "fetch_adjusted_closes", fake_closes)
    monkeypatch.setattr(cli.lookthrough, "_resolve_holdings", lambda syms: ({}, {}))

    runner.invoke(cli.app, ["substitutes", "VTI"])
    assert "912810QY7" not in asked["universe"]
    assert "SWVXX" not in asked["universe"]
    assert "VTI" in asked["universe"]
