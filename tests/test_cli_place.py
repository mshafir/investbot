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
from investbot.models import AccountRef

runner = CliRunner()

NOW = dt.datetime.now(dt.timezone.utc)
REF = AccountRef(accountNumber="123456789", hashValue="HASH")


def quotes(**by_symbol):
    return {
        symbol: TradableQuote(symbol, Decimal(bid), Decimal(ask), NOW)
        for symbol, (bid, ask) in by_symbol.items()
    }


def patch(monkeypatch, captured, quote_data=None):
    def fake_execute(proposals, **kwargs):
        captured["proposals"] = list(proposals)
        captured.update(kwargs)
        return ExecutionReport(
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


ONE_BUY = '[[order]]\nsymbol="VSGX"\nside="BUY"\nnotional="9000"\n'


def test_place_defaults_to_dry_run(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    result = runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY)])
    assert result.exit_code == 0
    assert captured["live"] is False


def test_live_flag_is_passed_through(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), "--live"])
    assert captured["live"] is True


def test_a_buy_is_sized_from_the_ask(monkeypatch, tmp_path):
    """9000 / 54.20 = 166.05 shares, which build() rounds down to 166.
    Sizing on the bid would over-order by the spread."""
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY)])
    order = captured["proposals"][0]
    assert order.estimated_price == Decimal("54.20")
    assert order.quantity == Decimal("9000") / Decimal("54.20")


def test_a_sell_is_sized_from_the_bid(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY.replace("BUY", "SELL"))])
    assert captured["proposals"][0].estimated_price == Decimal("54.18")


def test_an_explicit_limit_reaches_the_proposal(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(
        tmp_path, ONE_BUY.rstrip() + '\nlimit="54.00"\n')])
    assert captured["proposals"][0].limit == Decimal("54.00")


def test_an_explicit_limit_sizes_the_order(monkeypatch, tmp_path):
    """Sizing on the ask while pricing at the limit would spend more than
    the notional says once the order fills."""
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(
        tmp_path, ONE_BUY.rstrip() + '\nlimit="50.00"\n')])
    assert captured["proposals"][0].estimated_price == Decimal("50.00")


def test_no_limit_leaves_the_proposal_marketable(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY)])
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
        '[[order]]\nsymbol="VSGX"\nside="BUY"\nnotional="9000"\n')])
    assert [p.symbol for p in captured["proposals"]] == ["TIP", "VSGX"]


def test_max_orders_is_passed_through(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), "--max-orders", "3"])
    assert captured["max_orders"] == 3


def test_max_orders_defaults_to_one(monkeypatch, tmp_path):
    """The cautious default: a batch is placed by asking for it."""
    captured = {}
    patch(monkeypatch, captured)
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY)])
    assert captured["max_orders"] == 1


def test_a_symbol_with_no_quote_is_not_sized(monkeypatch, tmp_path):
    """It reaches the pipeline unsized so the pipeline reports 'no quote
    available' -- the CLI must not invent a price to get past this."""
    captured = {}
    patch(monkeypatch, captured, quote_data={})
    result = runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY)])
    assert result.exit_code == 0
    assert captured["proposals"][0].quantity == Decimal("0")


def test_a_stale_quote_is_not_sized(monkeypatch, tmp_path):
    """Sizing off a stale price is how a notional becomes the wrong number
    of shares. Let the pipeline refuse it by its own staleness rule."""
    captured = {}
    patch(monkeypatch, captured, quote_data={
        "VSGX": TradableQuote("VSGX", Decimal("54.18"), Decimal("54.20"),
                              NOW - dt.timedelta(hours=2))})
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY)])
    assert captured["proposals"][0].quantity == Decimal("0")


def test_a_malformed_file_places_nothing(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    result = runner.invoke(cli.app, ["place", write(
        tmp_path, '[[order]]\nsymbol="V"\nside="buy"\nnotional="1"\n')])
    assert result.exit_code != 0
    assert "side" in result.stdout
    assert "proposals" not in captured


def test_a_missing_file_places_nothing(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    result = runner.invoke(cli.app, ["place", str(tmp_path / "nope.toml")])
    assert result.exit_code != 0
    assert "proposals" not in captured


def test_place_never_prints_a_full_account_number(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    result = runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY)])
    assert "123456789" not in result.stdout
    assert "****6789" in result.stdout


def test_dry_run_says_it_placed_nothing(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured)
    result = runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY)])
    assert "nothing was placed" in result.stdout.lower()
