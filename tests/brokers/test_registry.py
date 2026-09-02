"""Broker selection is config, not code."""
from types import SimpleNamespace

import pytest

from investbot.brokers import REGISTRY, load_broker
from investbot.brokers.fake import FakeBroker
from investbot.errors import InvestbotError


def test_schwab_and_fake_are_registered():
    load_broker(SimpleNamespace(broker="fake"))
    assert {"schwab", "fake"} <= set(REGISTRY)


def test_unknown_broker_names_the_choices():
    with pytest.raises(InvestbotError, match="schwab"):
        load_broker(SimpleNamespace(broker="etrade"))


def test_fake_is_loadable_by_name():
    assert isinstance(load_broker(SimpleNamespace(broker="fake")), FakeBroker)


def test_settings_default_to_schwab():
    from investbot.config import Settings
    assert Settings.model_fields["broker"].default == "schwab"
