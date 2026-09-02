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
