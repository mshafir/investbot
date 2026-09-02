"""Each CLI subcommand module owns exactly the commands its name says.

The split exists so a change to trading cannot be hidden in a diff of
inspection code. A command drifting between modules undoes that.
"""
import importlib

import pytest


@pytest.mark.parametrize("module,commands", [
    ("auth", {"auth", "init", "token", "doctor"}),
    ("inspect", {"positions", "balances", "allocation", "quotes", "drift",
                 "expenses", "substitutes"}),
    ("backtest", {"backtest"}),
    ("lookthrough", {"sector_exposure_command", "lookthrough", "overlap"}),
    ("tax", {"import_transactions", "lots", "harvest", "ledger_export",
             "import_positions", "import_realized", "import_lots", "gains", "sync"}),
    ("trade", {"place", "execute", "orders", "audit"}),
    ("plan", {"goals", "plan"}),
])
def test_module_registers_exactly_its_commands(module, commands):
    from investbot import cli

    mod = importlib.import_module(f"investbot.cli.{module}")
    registered = {
        c.callback.__name__ for c in cli.app.registered_commands
        if c.callback.__module__ == mod.__name__
    }
    assert registered == commands


def test_the_package_init_registers_no_commands_itself():
    """__init__ holds app and shared helpers. A command left there is a
    command that escaped the split."""
    from investbot import cli

    stragglers = {
        c.callback.__name__ for c in cli.app.registered_commands
        if c.callback.__module__ == "investbot.cli"
    }
    assert stragglers == set()


def test_every_command_is_in_exactly_one_module():
    from investbot import cli

    names = [c.callback.__name__ for c in cli.app.registered_commands]
    assert len(names) == len(set(names))
    assert len(names) == 30, names  # 28 at the split, plus `audit` and `doctor`
