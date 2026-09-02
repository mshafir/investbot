from pathlib import Path
import pytest
from investbot.config import Settings, load_settings


def test_settings_read_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("SCHWAB_APP_KEY", "key123")
    monkeypatch.setenv("SCHWAB_APP_SECRET", "secret456")
    monkeypatch.setenv("TOKEN_PATH", str(tmp_path / "token.json"))
    s = load_settings(_env_file=None)
    assert s.schwab_app_key == "key123"
    assert s.schwab_app_secret == "secret456"
    assert s.token_path == tmp_path / "token.json"


def test_callback_url_defaults_to_loopback(monkeypatch):
    monkeypatch.setenv("SCHWAB_APP_KEY", "k")
    monkeypatch.setenv("SCHWAB_APP_SECRET", "s")
    s = load_settings(_env_file=None)
    assert s.schwab_callback_url == "https://127.0.0.1:8182"


def test_token_path_expands_tilde(monkeypatch):
    monkeypatch.setenv("SCHWAB_APP_KEY", "k")
    monkeypatch.setenv("SCHWAB_APP_SECRET", "s")
    monkeypatch.setenv("TOKEN_PATH", "~/somewhere/token.json")
    s = load_settings(_env_file=None)
    assert "~" not in str(s.token_path)
    assert s.token_path.is_absolute()


def test_missing_credentials_raises(monkeypatch):
    monkeypatch.delenv("SCHWAB_APP_KEY", raising=False)
    monkeypatch.delenv("SCHWAB_APP_SECRET", raising=False)
    with pytest.raises(Exception):
        load_settings(_env_file=None)
