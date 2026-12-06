"""The eval writeups must stay honest: cited numbers, no clearance claim."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WRITEUP = ROOT / "eval" / "WRITEUP.md"
# One writeup per later model run, so the first account stays as it was.
RUN_WRITEUPS = (
    ROOT / "eval" / "WRITEUP-2026-12-05.md",
    ROOT / "eval" / "WRITEUP-2026-12-06.md",
)
ALL_WRITEUPS = (WRITEUP, *RUN_WRITEUPS)
README = ROOT / "README.md"
MIN_WORDS = 800
MAX_WORDS = 1500
# Title or body must not claim the pack is a clearance or a go-fly result.
FORBIDDEN = (
    "cleared for flight",
    "operational clearance",
    "safe to fly",
    "ready to fly",
    "flight-ready",
    "flight authorization from this pack",
)

_each_writeup = pytest.mark.parametrize("path", ALL_WRITEUPS, ids=lambda path: path.name)


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _words(text: str) -> list[str]:
    return text.split()


@_each_writeup
def test_the_writeup_is_between_800_and_1500_words(path: Path) -> None:
    count = len(_words(_text(path)))
    assert MIN_WORDS <= count <= MAX_WORDS, count


@_each_writeup
def test_the_title_does_not_imply_operational_clearance(path: Path) -> None:
    title = _text(path).lstrip().splitlines()[0].lower()
    assert title.startswith("# ")
    for phrase in ("clearance", "operational eval", "ready for flight", "safe to fly"):
        assert phrase not in title, phrase


@_each_writeup
def test_the_body_makes_no_operational_claim(path: Path) -> None:
    lower = _text(path).lower()
    for phrase in FORBIDDEN:
        assert phrase not in lower, phrase


@_each_writeup
def test_every_numbered_paragraph_cites_eval_results(path: Path) -> None:
    """A figure without a results path is how invented numbers sneak in."""
    body = []
    for block in re.split(r"\n\s*\n", _text(path)):
        lines = [line for line in block.splitlines() if not line.startswith("#")]
        body.append("\n".join(lines).strip())
    missing = [
        para[:160]
        for para in body
        if para and re.search(r"\d", para) and "eval/results/" not in para
    ]
    assert missing == [], missing


@pytest.mark.parametrize("path", RUN_WRITEUPS, ids=lambda path: path.name)
def test_the_first_writeup_points_at_each_later_run(path: Path) -> None:
    assert path.name in _text(WRITEUP)


def test_readme_links_the_writeup() -> None:
    text = README.read_text(encoding="utf-8")
    assert "eval/WRITEUP.md" in text
    opening = text.split("\n## Contents\n", 1)[0]
    assert "eval/WRITEUP.md" in opening
