"""Shared test guards.

The default suite must never make a network call. `addopts` deselects the
contract tests, but nothing stopped an ordinary unit test from reaching the
network -- and adding `investbot substitutes`' EDGAR lookup silently did
exactly that on 2026-08-25. This fails such a test loudly instead.
"""
import pytest


@pytest.fixture(autouse=True)
def _no_network(request, monkeypatch):
    """Refuse real HTTP in every test that is not marked `contract`."""
    if request.node.get_closest_marker("contract"):
        return

    import httpx

    def _refuse(*args, **kwargs):
        raise AssertionError(
            "This test attempted a real HTTP request. The default suite is "
            "offline; inject a fake fetcher or stub the call."
        )

    for name in ("get", "post", "put", "delete", "patch", "request"):
        monkeypatch.setattr(httpx, name, _refuse, raising=False)
