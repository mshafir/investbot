from decimal import Decimal
from types import SimpleNamespace

from typer.testing import CliRunner

from investbot import cli
from investbot.execute import ExecutionReport, Outcome

runner = CliRunner()


def patch(monkeypatch, report=None, captured=None):
    def fake_execute(proposals, **kwargs):
        if captured is not None:
            captured.update(kwargs)
        return report or ExecutionReport(
            outcomes=(Outcome("VTI", "BUY", "would_place", "BUY 10 @ 100.10",
                              notional=Decimal("1001.00")),),
            armed=kwargs.get("live", False),
        )

    monkeypatch.setattr(cli, "execute_orders", fake_execute)
    monkeypatch.setattr(cli, "load_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(cli, "_load_policy", lambda p: object())
    monkeypatch.setattr(cli, "load_limits", lambda p: object())
    monkeypatch.setattr(cli.trade, "_execution_inputs", lambda *a, **kw: {
        "session": object(),
        "account": SimpleNamespace(account_number="123456789",
                                   display_number="****6789"),
        "account_hash": "HASH", "quotes": {}, "market_hours": {},
        "open_orders": [], "proposals": [],
    })


def test_execute_defaults_to_dry_run(monkeypatch):
    captured = {}
    patch(monkeypatch, captured=captured)
    result = runner.invoke(cli.app, ["execute"])
    assert result.exit_code == 0
    assert captured["live"] is False


def test_execute_has_no_live_flag(monkeypatch):
    """Disarmed 2026-09-02. These are bulk proposals nothing has read line
    by line, and the strategy has no notion of a wash-sale deferral -- it
    proposed buying NUKZ and SUSC inside their 31-day windows. Arming moved
    to `place`, which takes named orders from a file."""
    captured = {}
    patch(monkeypatch, captured=captured)
    result = runner.invoke(cli.app, ["execute", "--live"])
    assert result.exit_code != 0
    assert "no such option" in result.output.lower()


def test_execute_passes_live_false_whatever_happens(monkeypatch):
    captured = {}
    patch(monkeypatch, captured=captured)
    runner.invoke(cli.app, ["execute"])
    assert captured["live"] is False


def test_output_says_it_can_place_nothing(monkeypatch):
    patch(monkeypatch)
    result = runner.invoke(cli.app, ["execute"])
    assert "PROPOSED" in result.stdout
    assert "cannot place an order" in result.stdout.lower()
    assert "investbot place" in result.stdout


def test_max_orders_defaults_to_showing_the_whole_proposal(monkeypatch):
    """A cap of 1 made sense when this could place. As a report, truncating
    at one line hides the rest of what the strategy wants."""
    captured = {}
    patch(monkeypatch, captured=captured)
    runner.invoke(cli.app, ["execute"])
    assert captured["max_orders"] == 20


def test_max_orders_is_overridable(monkeypatch):
    captured = {}
    patch(monkeypatch, captured=captured)
    runner.invoke(cli.app, ["execute", "--max-orders", "5"])
    assert captured["max_orders"] == 5


def test_aborted_run_exits_nonzero(monkeypatch):
    patch(monkeypatch, report=ExecutionReport(
        aborted=True, abort_reason="Not a trading day."))
    result = runner.invoke(cli.app, ["execute"])
    assert result.exit_code == 1
    assert "ABORTED" in result.stdout


def test_output_redacts_the_account_number(monkeypatch):
    patch(monkeypatch)
    assert "123456789" not in runner.invoke(cli.app, ["execute"]).stdout


def test_an_order_id_is_shown_when_one_exists(monkeypatch):
    """execute cannot place, but it renders whatever the report carries;
    the id must survive to the screen for the `place` path that can."""
    patch(monkeypatch, report=ExecutionReport(
        outcomes=(Outcome("VTI", "BUY", "placed", "BUY 10 @ 100.10", order_id=42),),
        armed=False))
    result = runner.invoke(cli.app, ["execute"])
    assert "order 42" in result.stdout


def test_orders_command_redacts_account_numbers(monkeypatch):
    """Regression: this printed the full account number."""
    from investbot.models import AccountRef

    from investbot.brokers.fake import FakeBroker

    ref = AccountRef(accountNumber="53986789", hashValue="ABCDEF0123456789")
    monkeypatch.setattr(cli, "_broker", lambda: FakeBroker(refs=[ref]))
    result = runner.invoke(cli.app, ["orders"])
    assert result.exit_code == 0
    assert "53986789" not in result.stdout
    assert "****6789" in result.stdout


def test_orders_command_lists_records(monkeypatch):
    import datetime as dt
    from decimal import Decimal as D

    from investbot.brokers.fake import FakeBroker
    from investbot.brokers.protocol import OrderRecord
    from investbot.models import AccountRef

    ref = AccountRef(accountNumber="53986789", hashValue="ABCDEF0123456789")
    rec = OrderRecord(42, "TIP", "BUY", D("3"), "FILLED", dt.date.today())
    monkeypatch.setattr(cli, "_broker", lambda: FakeBroker(refs=[ref], orders=[rec]))
    out = runner.invoke(cli.app, ["orders"]).stdout
    assert "TIP" in out and "FILLED" in out and "order 42" in out
