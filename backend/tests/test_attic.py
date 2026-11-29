"""The attic lists feeder repositories so they do not compete with this one.

The root README should point here, not sideways at earlier planners.
"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
README = (ROOT / "README.md").read_text(encoding="utf-8")
ATTIC = ROOT / "attic" / "README.md"
TEMPLATE = ROOT / ".github" / "ISSUE_TEMPLATE" / "attic.yml"

FEEDERS = (
    "blue_uas_starter",
    "suas-llm-assistant",
)


def test_attic_readme_exists() -> None:
    assert ATTIC.is_file()


def test_each_feeder_is_named_with_what_it_contributed() -> None:
    text = ATTIC.read_text(encoding="utf-8")
    for name in FEEDERS:
        assert name in text, name
        assert f"https://github.com/MatthewK84/{name}" in text
    assert "contributed" in text.lower() or "fed" in text.lower() or "kept" in text.lower()


def test_the_attic_template_titles_parked_ideas() -> None:
    """Kept from the retired showcase-freeze test: the `attic:` prefix is the
    only thing that makes a parked idea findable, and it outlived the freeze
    the template was first written for."""
    assert TEMPLATE.is_file(), "expected .github/ISSUE_TEMPLATE/attic.yml"
    loaded = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    assert str(loaded.get("title", "")).startswith("attic:")


def test_the_attic_template_does_not_gate_on_a_finished_freeze() -> None:
    """A template that tells a contributor to wait for a lifted freeze is wrong."""
    text = TEMPLATE.read_text(encoding="utf-8").lower()
    assert "freeze" not in text


def test_the_root_readme_points_at_the_attic_not_sideways() -> None:
    assert "attic/README.md" in README
    assert "see my other planner" not in README.lower()
    for name in FEEDERS:
        assert f"github.com/MatthewK84/{name}" not in README
