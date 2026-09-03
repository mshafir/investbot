"""`investbot place` -- the only path that may reach /orders.

`execute` derives bulk proposals from the rebalancer; this places exactly
what a human wrote down and read back. Share counts are derived from a live
quote at run time, because a share count written into a file is stale by the
time the file is armed.
"""
import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

from typer.testing import CliRunner

from investbot import cli
from investbot.brokers.fake import FakeBroker
from investbot.brokers.protocol import TradableQuote
from investbot.execute import ExecutionReport, Outcome
from investbot.ledger import Ledger, PlacementRow
from investbot.models import AccountRef

runner = CliRunner()

NOW = dt.datetime.now(dt.timezone.utc)
REF = AccountRef(accountNumber="123456789", hashValue="HASH")


def quotes(**by_symbol):
    return {
        symbol: TradableQuote(symbol, Decimal(bid), Decimal(ask), NOW)
        for symbol, (bid, ask) in by_symbol.items()
    }


def patch(monkeypatch, captured, quote_data=None, report=None):
    def fake_execute(proposals, **kwargs):
        captured["proposals"] = list(proposals)
        captured.update(kwargs)
        return report or ExecutionReport(
            outcomes=tuple(
                Outcome(p.symbol, p.side, "would_place", f"{p.side} {p.quantity}")
                for p in proposals
            ),
            armed=kwargs.get("live", False),
        )

    monkeypatch.setattr(cli, "execute_orders", fake_execute)
    monkeypatch.setattr(cli, "_load_policy", lambda p: object())
    monkeypatch.setattr(cli, "load_limits",
                        lambda p: SimpleNamespace(max_quote_age_s=600))
    broker = FakeBroker(
        refs=[REF],
        quotes=quote_data if quote_data is not None else quotes(VSGX=("54.18", "54.20")),
    )
    monkeypatch.setattr(cli.trade, "_execution_inputs", lambda *a, **kw: {
        "broker": broker,
        "account": SimpleNamespace(account_number="123456789",
                                   display_number="****6789"),
        "account_ref": REF,
        "proposals": [],
    })


def write(tmp_path, body):
    path = tmp_path / "orders.toml"
    path.write_text(body)
    return str(path)


def ledger_arg(tmp_path):
    return ["--ledger", str(tmp_path / "l.db")]


ONE_BUY = '[[order]]\nsymbol="VSGX"\nside="BUY"\nnotional="9000"\n'


def test_place_defaults_to_dry_run(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    result = runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), *ledger_arg(tmp_path)])
    assert result.exit_code == 0
    assert captured["live"] is False


def test_live_flag_is_passed_through(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), "--live", *ledger_arg(tmp_path)])
    assert captured["live"] is True


def test_a_buy_is_sized_from_the_ask(monkeypatch, tmp_path):
    """9000 / 54.20 = 166.05 shares, which build() rounds down to 166.
    Sizing on the bid would over-order by the spread."""
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), *ledger_arg(tmp_path)])
    order = captured["proposals"][0]
    assert order.estimated_price == Decimal("54.20")
    assert order.quantity == Decimal("9000") / Decimal("54.20")


def test_a_sell_is_sized_from_the_bid(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY.replace("BUY", "SELL")), *ledger_arg(tmp_path)])
    assert captured["proposals"][0].estimated_price == Decimal("54.18")


def test_an_explicit_limit_reaches_the_proposal(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(
        tmp_path, ONE_BUY.rstrip() + '\nlimit="54.00"\n'), *ledger_arg(tmp_path)])
    assert captured["proposals"][0].limit == Decimal("54.00")


def test_an_explicit_limit_sizes_the_order(monkeypatch, tmp_path):
    """Sizing on the ask while pricing at the limit would spend more than
    the notional says once the order fills."""
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(
        tmp_path, ONE_BUY.rstrip() + '\nlimit="50.00"\n'), *ledger_arg(tmp_path)])
    assert captured["proposals"][0].estimated_price == Decimal("50.00")


def test_no_limit_leaves_the_proposal_marketable(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), *ledger_arg(tmp_path)])
    assert captured["proposals"][0].limit is None


def test_file_order_is_preserved(monkeypatch, tmp_path):
    """--max-orders 1 places the FIRST order in the file, which is how the
    smallest proof-of-path order gets chosen."""
    captured = {}
    patch(monkeypatch, captured,
          quote_data=quotes(TIP=("106.80", "106.83"), VSGX=("54.18", "54.20")))
    runner.invoke(cli.app, ["place", write(
        tmp_path,
        '[[order]]\nsymbol="TIP"\nside="BUY"\nnotional="322"\n'
        '[[order]]\nsymbol="VSGX"\nside="BUY"\nnotional="9000"\n'), *ledger_arg(tmp_path)])
    assert [p.symbol for p in captured["proposals"]] == ["TIP", "VSGX"]


def test_max_orders_is_passed_through(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), "--max-orders", "3", *ledger_arg(tmp_path)])
    assert captured["max_orders"] == 3


def test_max_orders_defaults_to_one(monkeypatch, tmp_path):
    """The cautious default: a batch is placed by asking for it."""
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), *ledger_arg(tmp_path)])
    assert captured["max_orders"] == 1


def test_a_symbol_with_no_quote_is_not_sized(monkeypatch, tmp_path):
    """It reaches the pipeline unsized so the pipeline reports 'no quote
    available' -- the CLI must not invent a price to get past this."""
    captured = {}
    patch(monkeypatch, captured, quote_data={})
    result = runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), *ledger_arg(tmp_path)])
    assert result.exit_code == 0
    assert captured["proposals"][0].quantity == Decimal("0")


def test_a_stale_quote_is_not_sized(monkeypatch, tmp_path):
    """Sizing off a stale price is how a notional becomes the wrong number
    of shares. Let the pipeline refuse it by its own staleness rule."""
    captured = {}
    patch(monkeypatch, captured, quote_data={
        "VSGX": TradableQuote("VSGX", Decimal("54.18"), Decimal("54.20"),
                              NOW - dt.timedelta(hours=2))})
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), *ledger_arg(tmp_path)])
    assert captured["proposals"][0].quantity == Decimal("0")


def test_a_malformed_file_places_nothing(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    result = runner.invoke(cli.app, ["place", write(
        tmp_path, '[[order]]\nsymbol="V"\nside="buy"\nnotional="1"\n'), *ledger_arg(tmp_path)])
    assert result.exit_code != 0
    assert "side" in result.stdout
    assert "proposals" not in captured


def test_a_missing_file_places_nothing(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    result = runner.invoke(cli.app, ["place", str(tmp_path / "nope.toml"), *ledger_arg(tmp_path)])
    assert result.exit_code != 0
    assert "proposals" not in captured


def test_place_never_prints_a_full_account_number(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    result = runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), *ledger_arg(tmp_path)])
    assert "123456789" not in result.stdout
    assert "****6789" in result.stdout


def test_dry_run_says_it_placed_nothing(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    result = runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), *ledger_arg(tmp_path)])
    assert "nothing was placed" in result.stdout.lower()


# --- fill tracking ------------------------------------------------------


def test_a_placed_order_is_recorded_in_the_ledger(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured, report=ExecutionReport(
        outcomes=(Outcome("VSGX", "BUY", "placed", "BUY 108 @ 82.85", order_id=7,
                          notional=Decimal("8947.80"), shares=108,
                          limit_price=Decimal("82.85")),),
        armed=True))
    db = tmp_path / "l.db"
    result = runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), "--live",
                                     "--ledger", str(db)])
    assert result.exit_code == 0, result.output
    with Ledger(db) as led:
        (p,) = led.unsettled_placements()
    assert (p.symbol, p.side, p.shares, p.limit_price, p.order_id, p.status) == (
        "VSGX", "BUY", 108, Decimal("82.85"), 7, "PLACED")
    assert p.account == "6789"
    assert "recorded" in result.output.lower()


def test_a_dry_run_records_nothing(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    db = tmp_path / "l.db"
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), "--ledger", str(db)])
    with Ledger(db) as led:
        assert led.placements() == []


def test_an_unsettled_placement_refuses_the_same_order_again(monkeypatch, tmp_path):
    """The broker's list is same-day. Yesterday's fill left in the file is
    placed again unless something remembers."""
    captured = {}
    patch(monkeypatch, captured)
    db = tmp_path / "l.db"
    with Ledger(db) as led:
        led.record_placement(PlacementRow("r", "6789", "VSGX", "BUY", 108, Decimal("82.85"),
                                          7, NOW - dt.timedelta(days=1), "PLACED", None))
    result = runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), "--ledger", str(db)])
    assert result.exit_code == 1
    assert "VSGX" in result.output and "unsettled" in result.output.lower()
    assert "investbot sync" in result.output
    assert "proposals" not in captured      # never reached the pipeline


def test_a_settled_placement_does_not_block(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    db = tmp_path / "l.db"
    with Ledger(db) as led:
        led.record_placement(PlacementRow("r", "6789", "VSGX", "BUY", 108, Decimal("82.85"),
                                          7, NOW - dt.timedelta(days=1), "PLACED", None))
        led.settle_placement(7, status="FILLED", settled_at=NOW)
    result = runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), "--ledger", str(db)])
    assert result.exit_code == 0, result.output
    assert [p.symbol for p in captured["proposals"]] == ["VSGX"]


def test_only_the_blocked_order_is_dropped(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured,
          quote_data=quotes(TIP=("106.80", "106.83"), VSGX=("54.18", "54.20")))
    db = tmp_path / "l.db"
    with Ledger(db) as led:
        led.record_placement(PlacementRow("r", "6789", "TIP", "BUY", 3, Decimal("106.83"),
                                          7, NOW - dt.timedelta(days=1), "PLACED", None))
    result = runner.invoke(cli.app, ["place", write(
        tmp_path,
        '[[order]]\nsymbol="TIP"\nside="BUY"\nnotional="322"\n'
        '[[order]]\nsymbol="VSGX"\nside="BUY"\nnotional="9000"\n'), "--ledger", str(db)])
    assert result.exit_code == 0, result.output
    assert [p.symbol for p in captured["proposals"]] == ["VSGX"]
    assert "REFUSED" in result.output and "TIP" in result.output


# --- multi-account routing ----------------------------------------------------

ROTH = AccountRef(accountNumber="987654321", hashValue="ROTHHASH")


def patch_two_accounts(monkeypatch, captured):
    """Two accounts at the broker; the fake _execution_inputs resolves either."""
    calls = []

    def fake_execute(proposals, **kwargs):
        calls.append({"proposals": list(proposals), **kwargs})
        return ExecutionReport(
            outcomes=tuple(
                Outcome(p.symbol, p.side, "would_place", f"{p.side} {p.quantity}")
                for p in proposals
            ),
            armed=kwargs.get("live", False),
        )

    accounts = {
        "6789": (SimpleNamespace(account_number="123456789", display_number="****6789"), REF),
        "4321": (SimpleNamespace(account_number="987654321", display_number="****4321"), ROTH),
    }
    broker = FakeBroker(refs=[REF, ROTH], quotes=quotes(VSGX=("54.18", "54.20"),
                                                        SUSL=("137.00", "137.04")))

    def fake_inputs(policy, path, proposals=None, account_last4=None):
        last4 = account_last4 or "6789"
        if last4 not in accounts:
            import typer
            print(f"No account ****{last4} at the broker.")
            raise typer.Exit(1)
        account, ref = accounts[last4]
        return {"broker": broker, "account": account, "account_ref": ref, "proposals": []}

    monkeypatch.setattr(cli, "execute_orders", fake_execute)
    monkeypatch.setattr(cli, "_load_policy", lambda p: object())
    monkeypatch.setattr(cli, "load_limits", lambda p: SimpleNamespace(max_quote_age_s=600))
    monkeypatch.setattr(cli.trade, "_execution_inputs", fake_inputs)
    captured["calls"] = calls
    return calls


TWO_ACCOUNTS = (
    '[[order]]\nsymbol="VSGX"\nside="BUY"\nnotional="9000"\n'
    '[[order]]\nsymbol="SUSL"\nside="BUY"\nnotional="500"\naccount="4321"\n'
)


def test_orders_for_two_accounts_run_the_pipeline_once_per_account(monkeypatch, tmp_path):
    captured = {}
    calls = patch_two_accounts(monkeypatch, captured)
    result = runner.invoke(cli.app, ["place", write(tmp_path, TWO_ACCOUNTS),
                                     "--max-orders", "5", *ledger_arg(tmp_path)])
    assert result.exit_code == 0, result.output
    assert [(c["account_ref"].hash_value, [p.symbol for p in c["proposals"]]) for c in calls] == [
        ("HASH", ["VSGX"]), ("ROTHHASH", ["SUSL"])]
    assert "****6789" in result.output and "****4321" in result.output
    assert "987654321" not in result.output


def test_account_option_is_the_default_for_orders_without_their_own(monkeypatch, tmp_path):
    captured = {}
    calls = patch_two_accounts(monkeypatch, captured)
    result = runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), "--account", "4321",
                                     *ledger_arg(tmp_path)])
    assert result.exit_code == 0, result.output
    assert [c["account_ref"].hash_value for c in calls] == ["ROTHHASH"]


def test_the_run_cap_is_shared_across_accounts(monkeypatch, tmp_path):
    """--max-orders is per run, not per account: two accounts do not double it."""
    captured = {}
    calls = patch_two_accounts(monkeypatch, captured)
    result = runner.invoke(cli.app, ["place", write(tmp_path, TWO_ACCOUNTS),
                                     "--max-orders", "1", *ledger_arg(tmp_path)])
    assert result.exit_code == 0, result.output
    assert [c["max_orders"] for c in calls] == [1]          # second account never runs
    assert "capped" in result.output.lower()


def test_an_order_naming_an_unknown_account_is_refused_before_anything_runs(monkeypatch, tmp_path):
    captured = {}
    calls = patch_two_accounts(monkeypatch, captured)
    body = TWO_ACCOUNTS.replace('account="4321"', 'account="0000"')
    result = runner.invoke(cli.app, ["place", write(tmp_path, body), "--max-orders", "5",
                                     *ledger_arg(tmp_path)])
    assert result.exit_code == 1
    assert "0000" in result.output
    assert calls == []                                        # not even the good account ran


def test_placements_are_recorded_under_their_own_account(monkeypatch, tmp_path):
    captured = {}
    patch_two_accounts(monkeypatch, captured)

    def fake_execute(proposals, **kwargs):
        (p,) = proposals
        return ExecutionReport(outcomes=(Outcome(
            p.symbol, p.side, "placed", "x", order_id=1 if p.symbol == "VSGX" else 2,
            shares=1, limit_price=Decimal("1")),), armed=True)

    monkeypatch.setattr(cli, "execute_orders", fake_execute)
    db = tmp_path / "l.db"
    result = runner.invoke(cli.app, ["place", write(tmp_path, TWO_ACCOUNTS), "--live",
                                     "--max-orders", "5", "--ledger", str(db)])
    assert result.exit_code == 0, result.output
    with Ledger(db) as led:
        by_symbol = {p.symbol: p.account for p in led.unsettled_placements()}
    assert by_symbol == {"VSGX": "6789", "SUSL": "4321"}


def test_each_line_of_a_repeated_symbol_shows_its_own_reason(monkeypatch, tmp_path):
    """Reasons were keyed by symbol, so every line of a split order showed
    the last line's reason."""
    captured = {}
    patch(monkeypatch, captured)
    body = (
        '[[order]]\nsymbol="VSGX"\nside="BUY"\nnotional="4000"\nreason="first slice"\n'
        '[[order]]\nsymbol="VSGX"\nside="BUY"\nnotional="5000"\nreason="second slice"\n'
    )
    result = runner.invoke(cli.app, ["place", write(tmp_path, body), "--max-orders", "5",
                                     *ledger_arg(tmp_path)])
    assert result.exit_code == 0, result.output
    lines = [l for l in result.output.splitlines() if "VSGX" in l and "slice" in l]
    assert len(lines) == 2
    assert "first slice" in lines[0] and "second slice" in lines[1]
