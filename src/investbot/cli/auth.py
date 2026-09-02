"""Authorising with the broker and preparing a checkout."""
from pathlib import Path

import typer

from investbot import cli as _cli
from investbot.cli import app
from investbot.errors import InvestbotError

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
    """Authorize with Schwab. Resets the 7-day token clock."""
    settings = _cli._settings()
    try:
        client = _cli.login_manual(settings) if manual else _cli.login(settings)
    except InvestbotError as exc:
        typer.echo(f"Authorization failed: {exc}")
        raise typer.Exit(1)
    status = _cli.token_status(client)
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
        "  5. Read docs/SAFETY.md before touching risk.toml"
    )


@app.command()
def token() -> None:
    """Report how much life the refresh token has left."""
    settings = _cli._settings()
    try:
        client = _cli.load_client(settings)
    except InvestbotError as exc:
        typer.echo(str(exc))
        raise typer.Exit(1)

    status = _cli.token_status(client)
    typer.echo(f"Token: {status.describe()}")
    typer.echo(f"Expires: {status.expires_at.isoformat()}")
    if status.is_expired:
        raise typer.Exit(1)
