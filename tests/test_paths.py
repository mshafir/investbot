"""Data paths are overridable from the environment.

The defaults suit a single checkout; a user with several portfolios, or a
ledger they want on an encrypted volume, needs to move them without editing
source.
"""
import importlib
from pathlib import Path


def _reload(module_name, monkeypatch, **env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    module = importlib.import_module(module_name)
    return importlib.reload(module)


def test_ledger_path_honours_the_environment(monkeypatch):
    ledger = _reload("investbot.ledger", monkeypatch,
                     INVESTBOT_LEDGER_PATH="/tmp/elsewhere/ledger.db")
    assert ledger.DEFAULT_LEDGER_PATH == Path("/tmp/elsewhere/ledger.db")


def test_audit_path_honours_the_environment(monkeypatch):
    audit = _reload("investbot.audit", monkeypatch,
                    INVESTBOT_AUDIT_PATH="/tmp/elsewhere/audit.jsonl")
    assert audit.DEFAULT_AUDIT_PATH == Path("/tmp/elsewhere/audit.jsonl")


def test_cache_dir_honours_the_environment(monkeypatch):
    yahoo = _reload("investbot.yahoo", monkeypatch,
                    INVESTBOT_CACHE_DIR="/tmp/elsewhere/cache")
    edgar = _reload("investbot.edgar", monkeypatch,
                    INVESTBOT_CACHE_DIR="/tmp/elsewhere/cache")
    assert yahoo.CACHE_DIR == Path("/tmp/elsewhere/cache/yahoo")
    assert edgar.CACHE_DIR == Path("/tmp/elsewhere/cache/edgar")


def test_defaults_when_the_environment_is_silent(monkeypatch):
    for key in ("INVESTBOT_LEDGER_PATH", "INVESTBOT_AUDIT_PATH",
                "INVESTBOT_CACHE_DIR"):
        monkeypatch.delenv(key, raising=False)
    ledger = importlib.reload(importlib.import_module("investbot.ledger"))
    audit = importlib.reload(importlib.import_module("investbot.audit"))
    yahoo = importlib.reload(importlib.import_module("investbot.yahoo"))
    assert ledger.DEFAULT_LEDGER_PATH == Path("data/ledger.db")
    assert audit.DEFAULT_AUDIT_PATH == Path("~/.investbot/audit.jsonl")
    assert yahoo.CACHE_DIR == Path(".cache/yahoo")
