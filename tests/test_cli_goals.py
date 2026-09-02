"""Goals reach the person doing the translation, at the moment they translate."""
from decimal import Decimal
from types import SimpleNamespace

from typer.testing import CliRunner

from investbot import cli
from investbot.policy import AllocationPolicy, AssetClass, Goal

runner = CliRunner()

GOALS = (
    Goal(id="no_small_gains",
         statement="Never realise a gain to correct a drift under 1pp.",
         rationale="Tax for no change in risk.", enforced_by="judgment"),
    Goal(id="thematic_capped", statement="Thematic capped at 16%.",
         enforced_by="code", enforced_in="[classes] thematic"),
)

POLICY = AllocationPolicy(
    classes=(AssetClass("equity", Decimal("1.0"), ("VTI",)),),
    registrations={}, cash_equivalents=frozenset(), cash_yields={},
    candidates=("VTI",), min_order_value=Decimal("50"), goals=GOALS,
)


def test_goals_command_prints_every_goal(monkeypatch):
    monkeypatch.setattr(cli, "_load_policy", lambda p: POLICY)
    result = runner.invoke(cli.app, ["goals"])
    assert result.exit_code == 0, result.output
    assert "no_small_gains" in result.output
    assert "Never realise a gain" in result.output
    assert "Tax for no change in risk." in result.output
    assert "thematic_capped" in result.output


def test_goals_command_distinguishes_judgment_from_code(monkeypatch):
    """The translator needs to know which rules are theirs to apply."""
    monkeypatch.setattr(cli, "_load_policy", lambda p: POLICY)
    result = runner.invoke(cli.app, ["goals"])
    assert "judgment" in result.output
    assert "code" in result.output
    assert "[classes] thematic" in result.output


def test_goals_command_says_what_the_goals_are_for(monkeypatch):
    monkeypatch.setattr(cli, "_load_policy", lambda p: POLICY)
    result = runner.invoke(cli.app, ["goals"])
    assert "orders.toml" in result.output


def test_goals_command_with_none_declared_says_so(monkeypatch):
    bare = AllocationPolicy(
        classes=POLICY.classes, registrations={}, cash_equivalents=frozenset(),
        cash_yields={}, candidates=("VTI",), min_order_value=Decimal("50"),
    )
    monkeypatch.setattr(cli, "_load_policy", lambda p: bare)
    result = runner.invoke(cli.app, ["goals"])
    assert "no goals" in result.output.lower()
    assert "[[goals]]" in result.output


def test_plan_prints_the_judgment_goals_before_the_trades(monkeypatch, tmp_path):
    """They are what the reader applies to the trades that follow."""
    from tests.test_cli_live_quantities import patch as patch_accounts

    db = patch_accounts(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "_load_policy", lambda p: POLICY)
    result = runner.invoke(cli.app, ["plan", "--ledger", str(db)])
    assert result.exit_code == 0, result.output
    goals_at = result.output.index("no_small_gains")
    trades_at = result.output.index("WHEN")
    assert goals_at < trades_at
