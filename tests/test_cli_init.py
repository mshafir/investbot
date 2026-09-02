"""`investbot init` -- a checkout becomes a runnable install.

Three config files are gitignored because they name real holdings; each has
a committed example. init copies the examples into place and never
overwrites, because the file it would overwrite is the one with the real
holdings in it.
"""
from pathlib import Path

from typer.testing import CliRunner

from investbot import cli

runner = CliRunner()

ROOT = Path(__file__).parent.parent
EXAMPLES = ("portfolio", "risk", "orders")


def test_init_creates_every_private_config_from_its_example(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in EXAMPLES:
        (tmp_path / f"{name}.example.toml").write_text(f"# {name} example\n")
    result = runner.invoke(cli.app, ["init"])
    assert result.exit_code == 0, result.output
    for name in EXAMPLES:
        assert (tmp_path / f"{name}.toml").read_text() == f"# {name} example\n"


def test_init_never_overwrites_an_existing_file(tmp_path, monkeypatch):
    """The existing file is the one with the real holdings in it."""
    monkeypatch.chdir(tmp_path)
    for name in EXAMPLES:
        (tmp_path / f"{name}.example.toml").write_text("example\n")
    (tmp_path / "portfolio.toml").write_text("REAL HOLDINGS\n")
    result = runner.invoke(cli.app, ["init"])
    assert result.exit_code == 0
    assert (tmp_path / "portfolio.toml").read_text() == "REAL HOLDINGS\n"
    assert "portfolio.toml" in result.output and "kept" in result.output.lower()


def test_init_writes_an_env_template(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in EXAMPLES:
        (tmp_path / f"{name}.example.toml").write_text("example\n")
    (tmp_path / ".env.example").write_text("SCHWAB_APP_KEY=\n")
    runner.invoke(cli.app, ["init"])
    assert (tmp_path / ".env").read_text() == "SCHWAB_APP_KEY=\n"


def test_init_creates_the_data_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in EXAMPLES:
        (tmp_path / f"{name}.example.toml").write_text("example\n")
    runner.invoke(cli.app, ["init"])
    assert (tmp_path / "data").is_dir()


def test_init_says_what_to_do_next(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in EXAMPLES:
        (tmp_path / f"{name}.example.toml").write_text("example\n")
    result = runner.invoke(cli.app, ["init"])
    assert "investbot auth" in result.output
    assert "portfolio.toml" in result.output


def test_init_fails_closed_when_an_example_is_missing(tmp_path, monkeypatch):
    """Half an install is worse than none: a missing risk.toml means the
    allowlist check can never run."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "portfolio.example.toml").write_text("example\n")
    result = runner.invoke(cli.app, ["init"])
    assert result.exit_code != 0
    assert "risk.example.toml" in result.output


def test_the_repo_ships_every_example_init_needs():
    for name in EXAMPLES:
        assert (ROOT / f"{name}.example.toml").exists()
    assert (ROOT / ".env.example").exists()


# --- investbot doctor ----------------------------------------------------------

import datetime as dt  # noqa: E402
from decimal import Decimal  # noqa: E402

from investbot.brokers.fake import FakeBroker  # noqa: E402
from investbot.errors import TokenMissingError  # noqa: E402
from investbot.policy import AllocationPolicy, AssetClass  # noqa: E402
from investbot.risk import RiskLimits  # noqa: E402

POLICY = AllocationPolicy(
    classes=(AssetClass("equity", Decimal("0.60"), ("VTI",)),
             AssetClass("bonds", Decimal("0.40"), ("BND",))),
    registrations={}, cash_equivalents=frozenset(), cash_yields={},
    candidates=(), min_order_value=Decimal("50"),
)


def limits(**kw):
    base = dict(
        allowed_symbols=frozenset({"VTI"}), allowed_asset_types=frozenset({"EQUITY"}),
        max_order_value=Decimal("20000"), max_position_pct=Decimal("0.65"),
        max_orders_per_day=5, allow_options=False, allow_margin=False, allow_short=False,
    )
    base.update(kw)
    return RiskLimits(**base)


def _healthy(monkeypatch, tmp_path, lim=None, broker=None):
    monkeypatch.setattr(cli, "_load_policy", lambda p: POLICY)
    monkeypatch.setattr(cli, "load_limits", lambda p: lim or limits())
    monkeypatch.setattr(cli, "_broker", lambda: broker or FakeBroker(
        now=dt.datetime.now(dt.timezone.utc)))
    (tmp_path / "risk.toml").write_text("allowed_symbols = [\"VTI\"]\n")
    return ["--risk", str(tmp_path / "risk.toml"), "--ledger", str(tmp_path / "l.db"),
            "--orders", str(tmp_path / "orders.toml")]


def test_doctor_on_a_healthy_install_exits_zero(monkeypatch, tmp_path):
    args = _healthy(monkeypatch, tmp_path)
    result = runner.invoke(cli.app, ["doctor", *args])
    assert result.exit_code == 0, result.output
    levels = [line.split()[0] for line in result.output.splitlines() if line.strip()][:-1]
    assert levels and set(levels) == {"ok"}
    assert "0 failed, 0 warned" in result.output


def test_doctor_fails_on_an_allowlisted_symbol_the_policy_does_not_map(monkeypatch, tmp_path):
    args = _healthy(monkeypatch, tmp_path, lim=limits(allowed_symbols=frozenset({"VTI", "TSLA"})))
    result = runner.invoke(cli.app, ["doctor", *args])
    assert result.exit_code == 1
    assert "fail" in result.output and "allowlist_in_policy" in result.output
    assert "TSLA" in result.output


def test_doctor_runs_offline_checks_when_not_authorised(monkeypatch, tmp_path):
    def boom():
        raise TokenMissingError("no token")

    args = _healthy(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "_broker", boom)
    result = runner.invoke(cli.app, ["doctor", *args])
    assert result.exit_code == 0, result.output
    assert "warn" in result.output and "token_life" in result.output
    assert "allowlist_in_policy" in result.output


def test_doctor_strict_turns_warnings_into_failure(monkeypatch, tmp_path):
    args = _healthy(monkeypatch, tmp_path, lim=limits(max_order_value=Decimal("5000")))
    assert runner.invoke(cli.app, ["doctor", *args]).exit_code == 0
    assert runner.invoke(cli.app, ["doctor", *args, "--strict"]).exit_code == 1


def test_doctor_reads_quarantine_notes_from_the_risk_file(monkeypatch, tmp_path):
    args = _healthy(monkeypatch, tmp_path)
    (tmp_path / "risk.toml").write_text('# ICLN off until 2020-01-01\nallowed_symbols = ["VTI"]\n')
    result = runner.invoke(cli.app, ["doctor", *args])
    assert "expired_quarantines" in result.output and "2020-01-01" in result.output
