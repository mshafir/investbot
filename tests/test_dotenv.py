"""Values in .env reach os.environ, so every INVESTBOT_* override works
from the file and not only from a shell export.

pydantic-settings reads .env into a Settings object and nowhere else. The
path defaults and the EDGAR contact read os.environ at import time, so
without this a user sets INVESTBOT_EDGAR_CONTACT in .env exactly as told
and is refused anyway -- with a message telling them to set the thing
they just set.
"""
import os
import subprocess
import sys


def test_dotenv_is_loaded_on_package_import(tmp_path):
    (tmp_path / ".env").write_text("INVESTBOT_PROBE=from-dotenv\n")
    out = subprocess.run(
        [sys.executable, "-c",
         "import investbot, os; print(os.environ.get('INVESTBOT_PROBE'))"],
        cwd=tmp_path, capture_output=True, text=True, check=True,
        env={k: v for k, v in os.environ.items() if k != "INVESTBOT_PROBE"},
    )
    assert out.stdout.strip() == "from-dotenv"


def test_a_shell_export_wins_over_dotenv(tmp_path):
    """Explicit beats implicit: an operator overriding for one run must not
    be silently undone by the file."""
    (tmp_path / ".env").write_text("INVESTBOT_PROBE=from-dotenv\n")
    out = subprocess.run(
        [sys.executable, "-c",
         "import investbot, os; print(os.environ.get('INVESTBOT_PROBE'))"],
        cwd=tmp_path, capture_output=True, text=True, check=True,
        env={**os.environ, "INVESTBOT_PROBE": "from-shell"},
    )
    assert out.stdout.strip() == "from-shell"
