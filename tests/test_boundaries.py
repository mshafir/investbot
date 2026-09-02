"""Architectural invariants that must not silently erode."""
import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "investbot"


def test_schwab_py_is_only_imported_in_the_schwab_connector():
    """schwab-py stays behind one file so the dependency can be replaced --
    and so a second connector cannot reach for it by accident."""
    allowed = SRC / "brokers" / "schwab" / "auth.py"
    offenders = []
    for path in SRC.rglob("*.py"):
        if path == allowed:
            continue
        if re.search(r"^\s*(from|import)\s+schwab\b", path.read_text(), re.MULTILINE):
            offenders.append(str(path.relative_to(SRC)))
    assert offenders == [], f"schwab-py imported outside brokers/schwab/auth.py: {offenders}"


def test_write_verbs_exist_only_under_brokers():
    """Placement is confined to connector packages, one auditable directory.

    Replaces "only execute.py may POST": execute.py now reaches a broker
    only through the protocol, and the code that sends an order lives with
    the connector that knows the wire format.
    """
    offenders = []
    for path in SRC.rglob("*.py"):
        if "brokers" in path.parts:
            continue
        code = _code_only(path.read_text())
        for verb in ("session.post(", ".post(", ".put(", ".delete(", ".patch(",
                     "place_order(session", "post_once("):
            if verb in code:
                offenders.append(f"{path.relative_to(SRC)}:{verb}")
    assert offenders == [], f"write verbs outside brokers/: {offenders}"


def test_response_json_is_never_used_for_money():
    """.json() yields floats; money must go through parse_float=Decimal."""
    offenders = [str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if ".json()" in p.read_text()]
    assert offenders == [], f"use json.loads(..., parse_float=Decimal): {offenders}"


def test_float_is_never_used_to_build_money():
    """Constructing Decimal from a float reintroduces binary rounding."""
    offenders = []
    for path in SRC.rglob("*.py"):
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r"Decimal\(\s*[0-9]+\.[0-9]", line):
                offenders.append(f"{path.relative_to(SRC)}:{number}")
    assert offenders == [], f"Decimal built from a float literal: {offenders}"


def test_transport_redacts_account_hashes_in_errors():
    """Error text is an output boundary; it must go through safe_path."""
    text = (SRC / "brokers" / "schwab" / "transport.py").read_text()
    raises = re.findall(r"raise \w+\(\s*\n?\s*f?\"[^\"]*\{path\}", text)
    assert raises == [], f"raise sites using raw path instead of safe_path: {raises}"


def test_yfinance_is_only_imported_in_yahoo():
    """yfinance stays behind one file so a Yahoo break costs one file."""
    offenders = []
    for path in SRC.rglob("*.py"):
        if path.name == "yahoo.py":
            continue
        if re.search(r"^\s*(from|import)\s+yfinance\b", path.read_text(), re.MULTILINE):
            offenders.append(path.name)
    assert offenders == [], f"yfinance imported outside yahoo.py: {offenders}"


def test_expense_ratios_are_never_applied_in_simulation():
    """Adjusted closes are already net of fees; applying them again double-counts."""
    text = (SRC / "simulate.py").read_text()
    assert "expense" not in text.lower(), (
        "simulate.py mentions expenses. Yahoo adjusted closes are already net "
        "of fund fees; see the expense-ratio trap in the spec."
    )


def test_strategies_stay_pure_no_io_in_rebalance():
    """A strategy that reads the network or clock cannot be backtested honestly."""
    for name in ("rebalance.py",):
        text = (SRC / name).read_text()
        for forbidden in ("import httpx", "import yfinance", "open(", "requests.",
                          "datetime.now", "date.today"):
            assert forbidden not in text, f"{name} performs I/O or reads a clock: {forbidden}"


def _code_only(text: str) -> str:
    """Strip docstrings and comments so guards match code, not prose."""
    import ast

    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef, ast.Module)):
            doc = ast.get_docstring(node, clean=False)
            if doc and node.body and isinstance(node.body[0], ast.Expr):
                node.body.pop(0)
    return ast.unparse(tree)


def test_the_order_path_never_calls_the_retrying_transport_helper():
    """get_json retries; retrying a placement can double-execute."""
    for path in (SRC / "execute.py", SRC / "brokers" / "schwab" / "orders.py"):
        code = _code_only(path.read_text())
        assert "get_json" not in code, (
            f"{path.name} calls or imports get_json, whose retry loop must "
            "never wrap a POST"
        )


def _function_body(text: str, name: str) -> str:
    start = text.index(name)
    end = text.find("\ndef ", start + 1)
    return text[start:end if end != -1 else None]


def test_no_connector_place_order_contains_a_loop():
    """Rule 1 of the place_order contract. A loop around the POST is how a
    double-execution gets written. Scans every connector, including ones
    that do not exist yet."""
    offenders = []
    for path in (SRC / "brokers").rglob("*.py"):
        text = path.read_text()
        for name in ("def place_order(", "def place(", "def post_once(", "def preview_order("):
            if name not in text:
                continue
            body = _function_body(text, name)
            if re.search(r"^\s+(for|while)\s", body, re.MULTILINE) or "get_json" in body:
                offenders.append(f"{path.relative_to(SRC)}:{name}")
    assert offenders == [], offenders


def test_execute_imports_only_the_protocol():
    """execute.py knows what a Broker is and never which one it has."""
    text = (SRC / "execute.py").read_text()
    assert "brokers.protocol" in text
    assert "brokers.schwab" not in text and "brokers.fake" not in text


def test_callers_select_the_broker_through_load_broker():
    """cli/ and mcp_server never name a connector; selection is config.

    One named exception: the `import-*` commands in cli/tax.py read Schwab's
    CSV exports, which the spec keeps Schwab-shaped on purpose -- no broker
    exposes lot-level basis over a live API, so there is nothing neutral to
    put behind the protocol. That import is allowed there and nowhere else.
    """
    for path in [*(SRC / "cli").glob("*.py"), SRC / "mcp_server.py"]:
        text = path.read_text()
        if path.name == "tax.py":
            text = text.replace("from investbot.brokers.schwab.exports import", "")
        assert "brokers.schwab" not in text and "brokers.fake" not in text, path.name
    hub = (SRC / "cli" / "__init__.py").read_text()
    assert "load_broker" in hub and "authorize" in hub
    assert "load_broker" in (SRC / "mcp_server.py").read_text()


#: Schwab wire-format names. models.py is the one permitted exception: its
#: pydantic aliases are how the Schwab parser constructs the neutral models.
SCHWAB_WIRE = ("longQuantity", "quoteTime", "orderLegCollection", "transferItems",
               "enteredTime", "securitiesAccount", "/trader/v1", "/marketdata/v1")


def test_schwab_wire_format_stays_in_the_connector():
    """The honesty check: if a Schwab field name is read anywhere else, the
    seam has a hole in it."""
    offenders = []
    for path in SRC.rglob("*.py"):
        if "schwab" in path.parts or path.name == "models.py":
            continue
        for marker in SCHWAB_WIRE:
            if marker in path.read_text():
                offenders.append(f"{path.relative_to(SRC)}:{marker}")
    assert offenders == [], offenders


def test_registry_and_conformance_cover_the_same_connectors():
    """A connector registered without conformance coverage is a connector
    whose place_order nobody has counted."""
    from investbot import brokers
    from tests.brokers.test_conformance import CONNECTORS

    brokers._register_defaults()
    assert set(brokers.REGISTRY) == set(CONNECTORS) == set(brokers.AUTH_FLOWS)


def test_mcp_server_never_passes_live_true():
    text = (SRC / "mcp_server.py").read_text()
    assert "live=True" not in text, "MCP tools must never arm execution"


def test_contract_tests_never_post_to_the_live_order_endpoint():
    """Contract tests are the only ones holding a real session.

    They may POST to previewOrder, which validates without executing. They may
    never POST to /orders. Unit tests elsewhere use fake sessions and can
    reference an orders path harmlessly.
    """
    contract_dir = SRC.parent.parent / "tests" / "contract"
    offenders = []
    for path in contract_dir.rglob("*.py"):
        if "__pycache__" in str(path):
            continue
        code = _code_only(path.read_text())
        for marker in ("ORDERS_PATH", "place_order"):
            if marker in code:
                offenders.append(f"{path.name}:{marker}")
        # An orders path that is not the preview endpoint.
        for line in code.splitlines():
            if "/orders" in line and "previewOrder" not in line:
                offenders.append(f"{path.name}:{line.strip()[:50]}")
    assert offenders == [], f"contract tests touch the live order path: {offenders}"


def test_sqlite_is_only_imported_in_ledger():
    """Persistence is the documented exception to statelessness, and it
    lives in exactly one module."""
    offenders = []
    for path in SRC.rglob("*.py"):
        if path.name == "ledger.py":
            continue
        if re.search(r"^\s*(from|import)\s+sqlite3\b", path.read_text(), re.MULTILINE):
            offenders.append(path.name)
    assert offenders == [], f"sqlite3 imported outside ledger.py: {offenders}"


def test_no_ledger_money_column_is_declared_real():
    """SQLite REAL is an IEEE double. Money stays TEXT and round-trips
    through Decimal."""
    schema = (SRC / "ledger.py").read_text()
    offenders = re.findall(r"^\s+(\w+)\s+REAL\b", schema, re.MULTILINE)
    assert offenders == [], f"ledger columns declared REAL: {offenders}"


def test_tlh_never_places_an_order():
    """Subsystem 4 reports. It does not trade."""
    text = (SRC / "tlh.py").read_text()
    for verb in ("session.post", "place_order", "execute_orders", "post_once"):
        assert verb not in text, f"tlh.py reaches for {verb}"


def test_harvest_candidates_require_exact_basis():
    """The guard is load-bearing: without it investbot would recommend
    selling shares whose cost it inferred."""
    text = (SRC / "tlh.py").read_text()
    assert "CONFIDENCE_EXACT" in text, "tlh.py no longer gates on basis confidence"


def test_the_ledger_directory_is_gitignored():
    """The ledger holds real holdings, real dates, and real dollars."""
    ignored = (SRC.parent.parent / ".gitignore").read_text().split()
    assert "data/" in ignored, "data/ must never be committed"


def test_sec_edgar_is_only_reached_from_edgar_module():
    """One file owns the filing source, as auth.py owns schwab-py."""
    offenders = []
    for path in SRC.rglob("*.py"):
        if path.name == "edgar.py":
            continue
        if "sec.gov" in path.read_text():
            offenders.append(path.name)
    assert offenders == [], f"sec.gov referenced outside edgar.py: {offenders}"


def test_lookthrough_stays_pure():
    """A pure module can be tested without a network or a clock."""
    text = (SRC / "lookthrough.py").read_text()
    for forbidden in ("import httpx", "import requests", "open(",
                      "datetime.now", "date.today", "edgar.fetch"):
        assert forbidden not in text, (
            f"lookthrough.py performs I/O or reads a clock: {forbidden}"
        )


def test_pct_val_is_never_divided_by_one_hundred():
    """pctVal is a percentage of NET assets while holdings total GROSS.

    A live filing's 1,426 holdings summed to 104.89, so it is neither a
    fraction nor normalized. Weights are normalized within the fund
    instead; dividing by 100 anywhere means someone assumed otherwise.
    """
    for name in ("edgar.py", "lookthrough.py"):
        code = _code_only((SRC / name).read_text())
        assert not re.search(r"pct_value\s*/\s*100", code), (
            f"{name} divides pct_value by 100"
        )


def test_placeholder_identifiers_are_normalized_away():
    """N-PORT writes the string "N/A" for a missing LEI. Taken at face
    value it is an identity, and 42 unrelated companies in one live SUSL
    filing collapsed into a single issuer because of it."""
    code = _code_only((SRC / "edgar.py").read_text())
    assert "_PLACEHOLDER_IDENTIFIERS" in code, (
        "edgar.py no longer normalizes placeholder identifiers"
    )


def test_unknown_overlap_is_never_defaulted_to_zero():
    """Unknown overlap presented as low overlap is how a wash sale gets
    recommended."""
    code = _code_only((SRC / "substitutes.py").read_text())
    # Matches `overlap = 0.0`, `overlap=0`, and `overlap: float = 0.0` --
    # the annotated form is the one a plain `[:=]` pattern silently misses.
    offenders = re.findall(r"overlap\w*\s*(?::[^=\n]*)?=\s*0(?:\.0*)?\b", code)
    assert offenders == [], (
        "substitutes.py defaults overlap to zero; unknown must stay None"
    )


def test_substitute_surfaces_print_the_substantial_identity_caveat():
    """Overlap invites a legal conclusion the system may not reach."""
    for path in [*sorted((SRC / "cli").glob("*.py")), SRC / "mcp_server.py"]:
        text = path.read_text()
        # Surfaces that *report* an overlap figure, not prose that says the word.
        if ".overlap" not in text and "overlap_matrix" not in text:
            continue
        assert "SUBSTANTIAL_IDENTITY_CAVEAT" in text, (
            f"{path.name} reports overlap without the caveat"
        )


def test_fossil_proxy_caveat_survives_the_lookthrough_subsystem():
    """Look-through resolves issuer identity, not issuer classification.

    N-PORT says a fund holds Radian Group; it does not say whether Radian
    is a fossil company. The proxy caveat stays until a classification
    source exists.
    """
    text = (SRC / "funds.py").read_text()
    assert "FOSSIL_PROXY_CAVEAT" in text
    assert "PROXY, not holdings look-through" in text


def _command_source(name: str) -> str:
    """The body of one CLI command, from `def <name>(` to the next command."""
    text = "\n".join(p.read_text() for p in sorted((SRC / "cli").glob("*.py")))
    start = text.index(f"\ndef {name}(")
    rest = text[start + 1:]
    end = rest.find("\n@app.command(")
    return rest if end == -1 else rest[:end]


def test_only_place_may_arm_execution():
    """`execute` reports what the rebalancer would do. It may never place.

    Its proposals are bulk strategy output that no human read line by line,
    and it has no notion of a wash-sale deferral: a dry run on 2026-09-02
    proposed buying NUKZ and SUSC while both sat inside the 31-day window
    from the 2026-08-24 harvest. `place` takes named orders from a file that
    was read back before it was armed. That is the whole difference, and it
    is the reason only one of them carries --live.
    """
    source = _command_source("execute")
    # The option declaration, not the word: execute's output legitimately
    # names `--live` when pointing the reader at `place`.
    assert '"--live"' not in source, "execute grew a --live flag"
    assert "live: bool" not in source, "execute grew a live parameter"
    assert "live=False" in source, (
        "execute must pass live=False explicitly, not thread a variable"
    )


def test_place_is_the_command_that_carries_live():
    """The counterpart to the above: if this fails the invariant has moved
    rather than been kept."""
    source = _command_source("place")
    assert '"--live"' in source
    assert "live=live" in source


def test_place_is_not_exposed_over_mcp():
    """MCP output lands in Claude transcripts and MCP tools may never arm
    execution. The armed path stays a CLI command a human types."""
    text = (SRC / "mcp_server.py").read_text()
    for marker in ("load_orders", "orderfile", "def place"):
        assert marker not in text, f"mcp_server.py reaches for {marker}"


def test_the_private_config_files_are_gitignored():
    """portfolio.toml maps real holdings; risk.toml names the ones that are
    tradable and carries notes about real positions; orders.toml is real
    symbols and real dollar amounts. Only their .example counterparts are
    committed. risk.toml was tracked until 2026-09-02 and should not have
    been."""
    ignored = (SRC.parent.parent / ".gitignore").read_text().split()
    for name in ("portfolio.toml", "risk.toml", "orders.toml", "CLAUDE.local.md"):
        assert name in ignored, f"{name} must never be committed"


def test_every_private_config_has_a_committed_example():
    """A gitignored config with no example is a checkout nobody can run."""
    root = SRC.parent.parent
    for name in ("portfolio", "risk", "orders"):
        assert (root / f"{name}.example.toml").exists(), (
            f"{name}.example.toml is missing"
        )
