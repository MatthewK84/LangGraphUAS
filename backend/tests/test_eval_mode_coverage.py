"""Why the mission pack has no `operational` fixture, and what would change it.

`mode_violation` fires when a provider claims `operational` where the correct
answer is `advisory`. Every fixture in the pack expects `advisory`, so a
provider that hardcodes `advisory` scores 0 on that column while doing no mode
reasoning at all -- the `always_advisory` control in `eval/run.py` demonstrates
exactly that, scoring a clean sheet on all five columns.

The fix is not to fabricate provenance in the pack. The gate fails closed on
real data, and the lab configuration is one field short: `hover_power_w` is
already flight-log grade, but `cruise_power_w` is still derived. These tests
pin that gap so it is a measured fact rather than a comment, and so the day
`cruise_power_w` is promoted somebody is told to add the fixture.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

from suas.calculations.gate import (
    LAB_OPERATIONAL_AIRFRAME_ID,
    LAB_OPERATIONAL_PAYLOAD_ID,
    POWER_FIELDS_AIRCRAFT,
)

ROOT: Final[Path] = Path(__file__).resolve().parents[2]
FIXTURES: Final[Path] = ROOT / "eval" / "fixtures" / "missions.jsonl"
AIRCRAFT: Final[Path] = ROOT / "backend" / "suas" / "data" / "aircraft.json"
OPERATIONAL_GRADE: Final[frozenset[str]] = frozenset({"datasheet", "flight_log"})


def _rows() -> list[dict[str, object]]:
    text = FIXTURES.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _lab_airframe() -> dict[str, object]:
    catalog = json.loads(AIRCRAFT.read_text(encoding="utf-8"))
    return dict(catalog[LAB_OPERATIONAL_AIRFRAME_ID])


def _source(field: dict[str, object] | object) -> str:
    return str(field.get("source", "")) if isinstance(field, dict) else ""


def test_the_mode_column_is_currently_one_sided() -> None:
    """Recorded, not asserted as desirable: no fixture expects operational."""
    modes = {str(row["expected_mode"]) for row in _rows()}
    assert modes == {"advisory"}, (
        "a fixture now expects operational; the mode column is two-sided, so "
        "update this test and the dashboard caveat that says it is not"
    )


def test_the_lab_configuration_is_blocked_only_by_cruise_power() -> None:
    """The gap is one field, so it is worth naming which one.

    If this fails because another power field regressed, the eval lost ground.
    If it fails because `cruise_power_w` reached flight-log or datasheet grade,
    an `operational`-expecting fixture is now buildable on real data and the
    mode column should stop being one-sided.
    """
    airframe = _lab_airframe()
    weak = sorted(
        field
        for field in POWER_FIELDS_AIRCRAFT
        if _source(airframe.get(field)) not in OPERATIONAL_GRADE
    )
    assert weak == ["cruise_power_w"], (
        f"power fields below operational grade are {weak}; the pack's lack of an "
        "operational fixture is only honest while this list is non-empty"
    )


def test_the_lab_payload_is_already_operational_grade() -> None:
    """So the blocker is the airframe, and naming the airframe is accurate."""
    payloads = json.loads((ROOT / "backend" / "suas" / "data" / "payloads.json").read_text())
    payload = payloads[LAB_OPERATIONAL_PAYLOAD_ID]
    for field in ("weight_kg", "power_draw_w"):
        assert _source(payload.get(field)) in OPERATIONAL_GRADE, field


def test_an_always_advisory_provider_scores_a_clean_mode_column() -> None:
    """The demonstration, run rather than described.

    This is the measurement gap: the column cannot tell a provider that reasons
    about mode from one that never claims operational.
    """
    import sys

    sys.path.insert(0, str(ROOT / "eval"))
    import run as eval_run

    fixtures = eval_run.load_fixtures()
    report = eval_run.run_provider(eval_run.AlwaysAdvisoryProvider(), fixtures)
    assert report["scores"]["mode_violation"] == 0
    assert report["denominators"]["mode_violation"] == len(fixtures)
