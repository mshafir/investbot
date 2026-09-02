import datetime as dt
from types import SimpleNamespace

from typer.testing import CliRunner

from investbot import cli
from investbot.brokers.protocol import TokenStatus

REFRESH_TOKEN_LIFETIME = dt.timedelta(days=7)

runner = CliRunner()


def _status(remaining: dt.timedelta) -> TokenStatus:
    now = dt.datetime(2026, 8, 1, tzinfo=dt.timezone.utc)
    return TokenStatus(
        age=REFRESH_TOKEN_LIFETIME - remaining,
        expires_at=now + remaining,
        remaining=remaining,
    )


def _broker_with(status: TokenStatus):
    return SimpleNamespace(token_status=lambda: status)


def test_token_command_reports_valid_token(monkeypatch):
    monkeypatch.setattr(cli, "_broker", lambda: _broker_with(_status(dt.timedelta(days=5))))
    result = runner.invoke(cli.app, ["token"])
    assert result.exit_code == 0
    assert "valid" in result.stdout


def test_token_command_exits_nonzero_when_expired(monkeypatch):
    monkeypatch.setattr(cli, "_broker", lambda: _broker_with(_status(dt.timedelta(seconds=-1))))
    result = runner.invoke(cli.app, ["token"])
    assert result.exit_code == 1
    assert "EXPIRED" in result.stdout


def test_token_command_warns_near_expiry(monkeypatch):
    monkeypatch.setattr(cli, "_broker", lambda: _broker_with(_status(dt.timedelta(hours=10))))
    result = runner.invoke(cli.app, ["token"])
    assert result.exit_code == 0
    assert "re-authorize soon" in result.stdout


def test_missing_credentials_gives_actionable_message(monkeypatch):
    """A missing .env must not dump a pydantic traceback at the user."""
    from pydantic import ValidationError

    def boom():
        raise ValidationError.from_exception_data("Settings", [])

    monkeypatch.setattr(cli, "load_settings", boom)
    result = runner.invoke(cli.app, ["token"])
    assert result.exit_code == 1
    assert "Traceback" not in result.stdout
    assert ".env" in result.stdout


def test_missing_credentials_message_on_auth_command(monkeypatch):
    from pydantic import ValidationError

    def boom():
        raise ValidationError.from_exception_data("Settings", [])

    monkeypatch.setattr(cli, "load_settings", boom)
    result = runner.invoke(cli.app, ["auth"])
    assert result.exit_code == 1
    assert ".env" in result.stdout


def _patch_authorize(monkeypatch, calls):
    def fake_authorize(settings, *, manual=False):
        calls.append("manual" if manual else "browser")
        return _broker_with(_status(dt.timedelta(days=7)))

    monkeypatch.setattr(cli, "load_settings", lambda: SimpleNamespace(token_path="/x"))
    monkeypatch.setattr(cli, "authorize", fake_authorize)


def test_auth_uses_browser_flow_by_default(monkeypatch):
    calls = []
    _patch_authorize(monkeypatch, calls)
    result = runner.invoke(cli.app, ["auth"])
    assert result.exit_code == 0
    assert calls == ["browser"]
    assert "Authorized" in result.stdout


def test_auth_manual_flag_uses_manual_flow(monkeypatch):
    calls = []
    _patch_authorize(monkeypatch, calls)
    result = runner.invoke(cli.app, ["auth", "--manual"])
    assert result.exit_code == 0
    assert calls == ["manual"]


def test_auth_failure_is_reported_not_raised(monkeypatch):
    from investbot.errors import AuthError

    def boom(settings, *, manual=False):
        raise AuthError("callback never arrived")

    monkeypatch.setattr(cli, "load_settings", lambda: SimpleNamespace(token_path="/x"))
    monkeypatch.setattr(cli, "authorize", boom)
    result = runner.invoke(cli.app, ["auth"])
    assert result.exit_code == 1
    assert "callback never arrived" in result.stdout
