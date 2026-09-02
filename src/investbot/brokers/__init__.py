"""Brokerage connectors. One `Broker` per installation, chosen by config.

See docs/superpowers/specs/2026-09-02-broker-seam-design.md and
docs/CONNECTORS.md. A contributor registers a connector with one line in
`_register_defaults`; selection stays in `Settings.broker`.
"""
from typing import Callable

from ..errors import InvestbotError
from .protocol import Broker

REGISTRY: dict[str, Callable[..., Broker]] = {}


def _register_defaults() -> None:
    # Imported lazily so importing the package never pulls in schwab-py.
    from .fake import FakeBroker
    from .schwab import SchwabBroker

    REGISTRY.setdefault("schwab", SchwabBroker.from_settings)
    REGISTRY.setdefault("fake", FakeBroker.from_settings)
    AUTH_FLOWS.setdefault("schwab", SchwabBroker.authorize)
    AUTH_FLOWS.setdefault("fake", FakeBroker.authorize)


#: Interactive login per connector: (settings, manual: bool) -> Broker on
#: the fresh credential. Separate from REGISTRY because a login runs before
#: a token exists, which is exactly when from_settings would fail.
AUTH_FLOWS: dict[str, Callable[..., Broker]] = {}


def _factory(table: dict, settings):
    _register_defaults()
    name = getattr(settings, "broker", "schwab")
    try:
        return table[name]
    except KeyError:
        raise InvestbotError(
            f"Unknown broker {name!r}. Registered: {sorted(REGISTRY)}. "
            "Set BROKER in .env, or add a connector to brokers.REGISTRY."
        ) from None


def load_broker(settings) -> Broker:
    """The one broker this installation talks to, by `Settings.broker`."""
    return _factory(REGISTRY, settings)(settings)


def authorize(settings, *, manual: bool = False) -> Broker:
    """Run the configured connector's interactive login and return a Broker
    holding the new credential. `manual` is the copy-paste flow for a
    session with no local browser."""
    return _factory(AUTH_FLOWS, settings)(settings, manual)
