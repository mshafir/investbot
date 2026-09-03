"""The repo's Claude Code skills: valid frontmatter, triggers-only
descriptions, and the execution gate present in every skill that can place."""
import re
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parent.parent / ".claude" / "skills"
EXPECTED = {"onboarding-investbot", "briefing-portfolio", "deploying-cash",
            "rebalancing-and-harvesting"}


def _frontmatter(path: Path) -> dict:
    text = path.read_text()
    match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    assert match, f"{path} has no YAML frontmatter"
    fields = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields


def test_the_documented_skills_exist():
    assert {p.name for p in SKILLS.iterdir() if p.is_dir()} == EXPECTED
    for name in EXPECTED:
        assert (SKILLS / name / "SKILL.md").exists()


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_frontmatter_names_match_and_describe_when_not_how(name):
    fm = _frontmatter(SKILLS / name / "SKILL.md")
    assert fm["name"] == name
    assert re.fullmatch(r"[A-Za-z0-9-]+", fm["name"])
    assert fm["description"].startswith("Use when")
    assert len(fm["name"]) + len(fm["description"]) < 1024


@pytest.mark.parametrize("name", ["deploying-cash", "rebalancing-and-harvesting"])
def test_every_placing_skill_carries_the_execution_gate(name):
    """An agent drafting orders must be told, in the skill it loaded, that
    a go-ahead given before the dry run does not count."""
    text = (SKILLS / name / "SKILL.md").read_text()
    assert "## Execution gate" in text
    assert "--max-orders 1" in text
    assert "does not count" in text
    assert "audit --reconcile" in text


def test_no_skill_names_a_real_account_or_holding_size():
    """Skills are committed; the private half of a portfolio stays in
    CLAUDE.local.md."""
    for path in SKILLS.rglob("*.md"):
        assert not re.search(r"\*\*\*\*\d{4}", path.read_text()), path
