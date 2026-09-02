#!/usr/bin/env python3
"""Find real portfolio data in tracked files before a public push.

tests/test_fixture_anonymization.py guards the FIXTURES: it fails if any
value from a real capture survives into a committed one. This does the same
for everything else that is tracked -- tests, docs, source, config examples
-- because the tax subsystem's tests turned out to have been written
directly against real export rows, and nothing was checking.

Usage:  uv run python scripts/sweep_private_data.py [--tree DIR]

Exit 1 if anything is found. Run it against the export tree, not the
working tree, before the first public commit.

What it looks for:
  - every distinctive number in tests/fixtures/real/ AND exports/ (share
    counts with a fraction, amounts, ids), wherever it appears outside them
  - identity strings and account identifiers listed in PRIVATE below
Extend PRIVATE with anything you know is yours that the captures miss.
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
#: Sources of real values. Both gitignored. The API captures alone miss
#: everything that came in through a CSV export -- which is where the tax
#: subsystem's test rows were copied from.
SOURCES = [ROOT / "tests" / "fixtures" / "real", ROOT / "exports"]

#: Things the captures might not contain but must never ship. Keep this
#: list in a gitignored local file if it grows past what you are happy to
#: commit -- the list itself is a hint.
PRIVATE = [
    r"@gmail\.com",
    # Masked account and hash last-fours. Add yours; keep the file local if
    # the list itself becomes a hint.
    r"\*\*\*\*(1794|2681|2312|9869|AAA2|92D0)\b",
]

#: Numbers that look distinctive but are not: years, round thousands,
#: HTTP-ish, common prices.
BORING = re.compile(r"^(19|20)\d\d$|000$|^[0-9]{1,4}$")


def distinctive_values() -> set[str]:
    values: set[str] = set()
    files = [f for src in SOURCES if src.exists() for f in src.rglob("*")]
    for f in files:
        if not f.is_file():
            continue
        text = f.read_text(errors="ignore")
        for m in re.finditer(r"(?<![\w.])(\d{3,}(?:\.\d+)?)(?![\w.])", text):
            v = m.group(1)
            digits = v.replace(".", "")
            if "." in v and len(digits) >= 5:
                values.add(v)
            elif "." not in v and 5 <= len(v) <= 12 and not BORING.match(v):
                values.add(v)
    return values


#: Committed fixtures are checked too. They were skipped once on the
#: assumption that test_fixture_anonymization.py covered them; it did not
#: cover masked account numbers, and the real last-fours shipped.
SKIP_PREFIXES = ("tests/fixtures/real/", ".git/", ".venv/", "exports/")
#: Public market data -- volumes, shares outstanding, 52-week ranges. A
#: quote payload's numbers describe the fund, not the account.
SKIP_FILES = ("tests/fixtures/quotes.json",)


def tracked(tree: Path) -> list[Path]:
    """Files to sweep. `git ls-files` in a repo; every file in an export."""
    proc = subprocess.run(["git", "ls-files"], cwd=tree, capture_output=True,
                          text=True)
    if proc.returncode == 0:
        names = [p for p in proc.stdout.split("\n") if p]
    else:
        names = [str(f.relative_to(tree)) for f in tree.rglob("*") if f.is_file()]
    return [tree / p for p in names
            if not p.startswith(SKIP_PREFIXES) and p not in SKIP_FILES]


def main() -> int:
    tree = ROOT
    if len(sys.argv) == 3 and sys.argv[1] == "--tree":
        tree = Path(sys.argv[2]).resolve()

    values = distinctive_values()
    patterns = [re.compile(p) for p in PRIVATE]
    hits: dict[Path, set[str]] = {}

    for path in tracked(tree):
        if path.name == "LICENSE" or path.name == Path(__file__).name:
            continue
        try:
            text = path.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        for v in values:
            if v in text:
                hits.setdefault(path, set()).add(v)
        for p in patterns:
            if p.search(text):
                hits.setdefault(path, set()).add(p.pattern)

    print(f"{len(values)} distinctive values from real captures; "
          f"{len(patterns)} private patterns; tree: {tree}")
    if not hits:
        print("clean")
        return 0
    for path, found in sorted(hits.items()):
        rel = path.relative_to(tree)
        print(f"  {rel}: {', '.join(sorted(found)[:8])}"
              + (" ..." if len(found) > 8 else ""))
    print(f"\n{sum(len(v) for v in hits.values())} hits in {len(hits)} files. "
          "Replace with synthetic values that preserve each test's arithmetic.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
