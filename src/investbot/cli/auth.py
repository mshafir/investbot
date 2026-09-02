"""Authorising with the broker, preparing a checkout, and checking it."""
import datetime as _dt
from pathlib import Path

import typer

from investbot import cli as _cli
from investbot.cli import app
from investbot import doctor as _doctor
from investbot.errors import InvestbotError
from investbot.ledger import DEFAULT_LEDGER_PATH, Ledger

# Shared helpers and patched third-party names are looked up on the
# package at call time (_cli.<name>) so tests can monkeypatch them there.


@app.command()
def auth(
    manual: bool = typer.Option(
        False,
        "--manual",
        help="Copy-paste flow for headless/SSH sessions with no local browser.",
    )
) -> None:
    """Authorize with the broker. For Schwab, resets the 7-day token clock."""
    settings = _cli._settings()
    try:
        broker = _cli.authorize(settings, manual=manual)
    except InvestbotError as exc:
        typer.echo(f"Authorization failed: {exc}")
        raise typer.Exit(1)
    status = broker.token_status()
    typer.echo(f"Authorized. Token expires {status.expires_at.isoformat()}.")


@app.command()
def init() -> None:
    """Copy the example configs into place. Never overwrites.

    portfolio.toml, risk.toml and orders.toml are gitignored because they
    name real holdings; the file this would overwrite is the one with the
    real holdings in it.
    """
    import shutil

    pairs = [(f"{n}.example.toml", f"{n}.toml") for n in ("portfolio", "risk", "orders")]
    pairs.append((".env.example", ".env"))

    missing = [src for src, _ in pairs if src != ".env.example" and not Path(src).exists()]
    if missing:
        typer.echo("Not a complete checkout -- missing: " + ", ".join(missing))
        raise typer.Exit(1)

    for src, dst in pairs:
        if not Path(src).exists():
            continue
        if Path(dst).exists():
            typer.echo(f"  kept     {dst}  (already exists; not overwritten)")
            continue
        shutil.copyfile(src, dst)
        typer.echo(f"  created  {dst}")

    Path("data").mkdir(exist_ok=True)
    typer.echo("  created  data/  (ledger lives here; gitignored)")

    typer.echo(
        "\nNext:\n"
        "  1. Put your Schwab app key and secret in .env\n"
        "  2. investbot auth          -- one-time browser login; token lasts 7 days\n"
        "  3. Edit portfolio.toml     -- your classes, targets and goals\n"
        "  4. investbot positions     -- confirm it can see your accounts\n"
        "  5. investbot doctor        -- checks portfolio.toml and risk.toml agree\n"
        "  6. Read docs/SAFETY.md before touching risk.toml"
    )


@app.command()
def token() -> None:
    """Report how much life the broker credential has left."""
    status = _cli._broker().token_status()
    typer.echo(f"Token: {status.describe()}")
    typer.echo(f"Expires: {status.expires_at.isoformat()}")
    if status.is_expired:
        raise typer.Exit(1)


@app.command()
def doctor(
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
    risk_path: str = typer.Option("risk.toml", "--risk"),
    ledger_path: str = typer.Option(str(DEFAULT_LEDGER_PATH), "--ledger"),
    orders_path: str = typer.Option("orders.toml", "--orders"),
    strict: bool = typer.Option(
        False, "--strict", help="Exit non-zero on warnings too, for cron."
    ),
) -> None:
    """Validate the private config pair and the state around it.

    The cross-file rules that used to live in tests only the maintainer
    could run: allowlist within the policy, caps that clear the targets,
    quarantine notes that have expired, credential life, export age,
    unsettled placements. Exit 1 on any failure.
    """
    policy = _cli._load_policy(policy_path)
    limits = _cli.load_limits(Path(risk_path))
    risk_text = Path(risk_path).read_text() if Path(risk_path).exists() else ""

    # An unauthorised checkout still gets the offline checks; token_life
    # reports the gap instead of the whole command failing on it.
    try:
        broker = _cli._broker()
    except (InvestbotError, typer.Exit):
        broker = None

    ledger = Ledger(ledger_path) if Path(ledger_path).exists() else None
    try:
        findings = _doctor.run_checks(
            policy=policy, limits=limits, ledger=ledger, broker=broker,
            orders_path=Path(orders_path), today=_dt.date.today(), risk_text=risk_text,
        )
    finally:
        if ledger is not None:
            ledger.close()

    for f in findings:
        typer.echo(f"{f.level:<5} {f.check:<36} {f.message}")

    failed = sum(1 for f in findings if f.level == "fail")
    warned = sum(1 for f in findings if f.level == "warn")
    typer.echo(f"\n{len(findings)} checks: {failed} failed, {warned} warned.")
    if failed or (strict and warned):
        raise typer.Exit(1)
