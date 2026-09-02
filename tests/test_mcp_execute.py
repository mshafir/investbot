import asyncio
import json

from investbot import mcp_server
from investbot.execute import ExecutionReport, Outcome


def _inputs():
    return {
        "session": object(),
        "account": type("A", (), {"account_number": "123456789",
                                  "display_number": "****6789"})(),
        "account_hash": "HASH", "quotes": {}, "market_hours": {},
        "open_orders": [], "proposals": [],
    }


def test_preview_orders_tool_is_registered():
    names = {t.name for t in asyncio.run(mcp_server.server.list_tools())}
    assert "preview_orders" in names


def test_no_registered_tool_exposes_a_live_parameter():
    """A model must not be able to arm execution through a tool call.

    Checks the schemas actually advertised to clients, not the module
    namespace -- imported helpers are not an exposure surface.
    """
    for tool in asyncio.run(mcp_server.server.list_tools()):
        schema = tool.input_schema or {}
        properties = set((schema.get("properties") or {}))
        assert "live" not in properties, f"tool {tool.name} exposes 'live'"
        assert "execution_enabled" not in properties, (
            f"tool {tool.name} exposes 'execution_enabled'"
        )


def test_preview_orders_takes_no_arguments():
    """No parameter at all means no parameter that could change its behavior."""
    tool = next(t for t in asyncio.run(mcp_server.server.list_tools())
                if t.name == "preview_orders")
    assert not (tool.input_schema or {}).get("properties")


def test_preview_orders_hardcodes_dry_run(monkeypatch):
    captured = {}

    def fake_execute(proposals, **kwargs):
        captured.update(kwargs)
        return ExecutionReport(armed=False)

    monkeypatch.setattr(mcp_server, "execute_orders", fake_execute)
    monkeypatch.setattr("investbot.cli.trade._execution_inputs", lambda *a, **kw: _inputs())
    monkeypatch.setattr(mcp_server, "_policy", lambda: None)
    monkeypatch.setattr(mcp_server, "_limits", lambda: None)

    mcp_server.preview_orders()
    assert captured["live"] is False
    assert captured["max_orders"] == 0


def test_preview_result_is_json_serializable(monkeypatch):
    monkeypatch.setattr(mcp_server, "execute_orders", lambda p, **kw: ExecutionReport(
        outcomes=(Outcome("VTI", "BUY", "would_place", "BUY 10 @ 100.10"),)))
    monkeypatch.setattr("investbot.cli.trade._execution_inputs", lambda *a, **kw: _inputs())
    monkeypatch.setattr(mcp_server, "_policy", lambda: None)
    monkeypatch.setattr(mcp_server, "_limits", lambda: None)
    result = mcp_server.preview_orders()
    json.dumps(result)
    assert result["dry_run"] is True


def test_preview_reports_it_cannot_place(monkeypatch):
    monkeypatch.setattr(mcp_server, "execute_orders", lambda p, **kw: ExecutionReport())
    monkeypatch.setattr("investbot.cli.trade._execution_inputs", lambda *a, **kw: _inputs())
    monkeypatch.setattr(mcp_server, "_policy", lambda: None)
    monkeypatch.setattr(mcp_server, "_limits", lambda: None)
    assert "--live" in mcp_server.preview_orders()["note"]
