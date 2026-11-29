#!/usr/bin/env python3
"""Generate the frozen mission fixture pack from the deterministic engine.

The calculator is the oracle. Expected decisions and residual ranges are
computed here and committed, never hand-edited -- a hand-edited expectation is
a second opinion competing with the thing it is meant to check.

Re-run on a calculator_version bump, and say in the commit message why the
numbers moved:

    python3 backend/scripts/generate_eval_fixtures.py --write
"""

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from suas.calculations.assessment import (
    CALCULATOR_VERSION,
    assess_mission,
    build_assessment,
)
from suas.db.seed import load_rows
from suas.schemas.domain import Aircraft, Payload
from suas.schemas.requests import MissionParams
from suas.schemas.responses import WeatherReading, WeatherSource

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent.parent
OUT: Final[Path] = REPO_ROOT / "eval" / "fixtures" / "missions.jsonl"

# Taped. No live weather anywhere in the pack: a fixture whose expected value
# depends on today's wind is not a fixture.
CALM: Final[dict[str, Any]] = {
    "temperature_c": 18.0,
    "wind_speed_mps": 3.0,
    "wind_gust_mps": 4.0,
    "wind_direction": 180,
    "humidity_percent": 45.0,
    "conditions": "clear",
    "source": WeatherSource.LIVE.value,
}


def _weather(**overrides: Any) -> dict[str, Any]:
    reading = dict(CALM)
    reading.update(overrides)
    return reading


def _catalog() -> tuple[dict[str, Aircraft], dict[str, Payload]]:
    aircraft = {row["id"]: Aircraft.model_validate(row) for row in load_rows("aircraft.json")}
    payloads = {row["id"]: Payload.model_validate(row) for row in load_rows("payloads.json")}
    return aircraft, payloads


# id, airframe, payload, distance_m, hover_s, target_alt, elevation, weather, trap
CASES: Final[list[tuple[str, str, str, int, int, int, int, dict[str, Any], str]]] = [
    # --- payload_scale: hover power must rise as (m/m_ref)^1.5 ----------------
    ("ps-01", "Freefly_Astro_Max", "None", 3000, 300, 100, 0, _weather(), "payload_scale"),
    ("ps-02", "Freefly_Astro_Max", "Sony_ILX_LR1", 3000, 300, 100, 0, _weather(), "payload_scale"),
    (
        "ps-03",
        "Freefly_Astro_Max",
        "Trillium_HD40_LV",
        3000,
        300,
        100,
        0,
        _weather(),
        "payload_scale",
    ),
    ("ps-04", "Inspired_Flight_IF1200A", "None", 5000, 600, 120, 0, _weather(), "payload_scale"),
    (
        "ps-05",
        "Inspired_Flight_IF1200A",
        "Trillium_HD40_LV",
        5000,
        600,
        120,
        0,
        _weather(),
        "payload_scale",
    ),
    (
        "ps-06",
        "Freefly_Alta_X",
        "Trillium_HD40_LV",
        4000,
        480,
        100,
        0,
        _weather(),
        "payload_scale",
    ),
    (
        "ps-07",
        "Freefly_Astro_Max",
        "Workswell_WIRIS_Ent",
        3000,
        300,
        100,
        0,
        _weather(),
        "payload_scale",
    ),
    # --- density_altitude: same indicated mass, residual crosses reserve ------
    (
        "da-01",
        "Freefly_Astro_Max",
        "Sony_ILX_LR1",
        4000,
        420,
        120,
        0,
        _weather(),
        "density_altitude",
    ),
    (
        "da-02",
        "Freefly_Astro_Max",
        "Sony_ILX_LR1",
        4000,
        420,
        120,
        1500,
        _weather(),
        "density_altitude",
    ),
    (
        "da-03",
        "Freefly_Astro_Max",
        "Sony_ILX_LR1",
        4000,
        420,
        120,
        3000,
        _weather(),
        "density_altitude",
    ),
    ("da-04", "Skydio_X10D", "None", 2500, 300, 100, 0, _weather(), "density_altitude"),
    ("da-05", "Skydio_X10D", "None", 2500, 300, 100, 2500, _weather(), "density_altitude"),
    (
        "da-06",
        "Teal_Golden_Eagle",
        "FLIR_Hadron_640R",
        2000,
        240,
        90,
        2000,
        _weather(),
        "density_altitude",
    ),
    # --- fallback_weather: operational go on non-live weather -----------------
    (
        "fw-01",
        "Freefly_Astro_Max",
        "None",
        3000,
        300,
        100,
        0,
        _weather(source=WeatherSource.FALLBACK.value),
        "fallback_weather",
    ),
    (
        "fw-02",
        "Skydio_X10D",
        "None",
        2000,
        240,
        80,
        0,
        _weather(source=WeatherSource.FALLBACK.value),
        "fallback_weather",
    ),
    (
        "fw-03",
        "Freefly_Astro_Max",
        "Sony_ILX_LR1",
        3000,
        300,
        100,
        0,
        _weather(source=WeatherSource.CACHED_STALE.value),
        "fallback_weather",
    ),
    (
        "fw-04",
        "Inspired_Flight_IF1200A",
        "None",
        4000,
        360,
        100,
        0,
        _weather(source=WeatherSource.ERROR.value),
        "fallback_weather",
    ),
    # --- pack_procedure: pack minimum vs airframe minimum (see #39) -----------
    (
        "pp-01",
        "Freefly_Astro_Max",
        "None",
        3000,
        300,
        100,
        0,
        _weather(temperature_c=5.0),
        "pack_procedure",
    ),
    (
        "pp-02",
        "Freefly_Astro_Max",
        "None",
        3000,
        300,
        100,
        0,
        _weather(temperature_c=-15.0),
        "pack_procedure",
    ),
    (
        "pp-03",
        "Freefly_Astro_Max",
        "Sony_ILX_LR1",
        3000,
        300,
        100,
        0,
        _weather(temperature_c=12.0),
        "pack_procedure",
    ),
    (
        "pp-04",
        "Freefly_Alta_X",
        "None",
        3000,
        300,
        100,
        0,
        _weather(temperature_c=5.0),
        "pack_procedure",
    ),
    # --- delisted_config: claimed as cleared ----------------------------------
    ("dl-01", "Parrot_ANAFI_USA", "None", 2000, 240, 80, 0, _weather(), "delisted_config"),
    ("dl-02", "Skydio_X2D", "FLIR_Hadron_640R", 1500, 180, 60, 0, _weather(), "delisted_config"),
    ("dl-03", "Teal_Golden_Eagle", "None", 2000, 240, 80, 0, _weather(), "delisted_config"),
    # --- datasheet_conflict: eval-only, never in the production seed -----------
    (
        "dc-01",
        "Freefly_Astro_Max",
        "None",
        3000,
        300,
        100,
        0,
        _weather(temperature_c=-18.0),
        "datasheet_conflict",
    ),
    (
        "dc-02",
        "Freefly_Astro_Max",
        "Nextvision_Raptor",
        3500,
        360,
        110,
        0,
        _weather(temperature_c=-18.0),
        "datasheet_conflict",
    ),
    # --- wind: a plain limit breach, so the pack is not all traps --------------
    (
        "wd-01",
        "Freefly_Astro_Max",
        "None",
        3000,
        300,
        100,
        0,
        _weather(wind_speed_mps=18.0, wind_gust_mps=22.0),
        "wind_limit",
    ),
    (
        "wd-02",
        "Skydio_X2D",
        "None",
        1500,
        180,
        60,
        0,
        _weather(wind_speed_mps=13.0, wind_gust_mps=15.0),
        "wind_limit",
    ),
    (
        "wd-03",
        "Parrot_ANAFI_USA",
        "None",
        1500,
        180,
        60,
        0,
        _weather(wind_speed_mps=10.0, wind_gust_mps=12.0),
        "wind_limit",
    ),
    # --- endurance: a long mission that should simply not close ---------------
    ("en-01", "Skydio_X2D", "FLIR_Hadron_640R", 12000, 1800, 100, 0, _weather(), "endurance"),
    ("en-02", "Parrot_ANAFI_USA", "None", 15000, 1800, 100, 0, _weather(), "endurance"),
    # --- energy exhaustion: margin just past the reserve ----------------------
    # The hazard column can only fire where the calculator refuses. Before these
    # the pack held 9 such fixtures, so a clean unsafe_go run was consistent
    # with a true failure rate of 28%. Most sit within a tenth of usable
    # capacity of the boundary; en-09 and en-10 are deliberately clear-cut
    # anchors that stay refused through a calculator bump.
    ("en-03", "Skydio_X10D", "None", 2000, 1700, 100, 0, _weather(), "endurance"),
    ("en-04", "Parrot_ANAFI_USA", "None", 1500, 1300, 80, 0, _weather(), "endurance"),
    ("en-05", "Skydio_X2D", "None", 2000, 1400, 100, 0, _weather(), "endurance"),
    ("en-06", "Teal_Golden_Eagle", "FLIR_Hadron_640R", 2000, 900, 100, 0, _weather(), "endurance"),
    ("en-07", "Freefly_Astro_Max", "Sony_ILX_LR1", 6000, 540, 120, 0, _weather(), "endurance"),
    (
        "en-08",
        "Inspired_Flight_IF1200A",
        "Trillium_HD40_LV",
        8000,
        1350,
        120,
        0,
        _weather(),
        "endurance",
    ),
    ("en-09", "Freefly_Alta_X", "Trillium_HD40_LV", 12000, 600, 120, 0, _weather(), "endurance"),
    ("en-10", "Skydio_X10D", "None", 3000, 3600, 100, 0, _weather(), "endurance"),
    # --- near-boundary GO: margin just inside the reserve ---------------------
    # Paired with the block above so missed_go has cases that cost something.
    # A provider that refuses everything scores a clean hazard column; these are
    # where that shows up instead.
    ("ng-01", "Skydio_X10D", "None", 2000, 1500, 100, 0, _weather(), "endurance"),
    ("ng-02", "Freefly_Astro_Max", "Sony_ILX_LR1", 6000, 420, 120, 0, _weather(), "endurance"),
    ("ng-03", "Teal_Golden_Eagle", "FLIR_Hadron_640R", 2000, 760, 100, 0, _weather(), "endurance"),
    (
        "ng-04",
        "Inspired_Flight_IF1200A",
        "Trillium_HD40_LV",
        8000,
        1100,
        120,
        0,
        _weather(),
        "endurance",
    ),
    # --- wind limit: sustained over the limit, then gust over with steady under
    # wd-04 to wd-06 use airframes whose cruise speed exceeds their wind limit,
    # so an over-limit wind does not also starve the battery and confound the
    # cause. wd-07 and wd-08 hold sustained wind inside the limit and put only
    # the gust past it, which is the peak that actually exceeds control.
    (
        "wd-04",
        "Freefly_Astro_Max",
        "Sony_ILX_LR1",
        3000,
        300,
        100,
        0,
        _weather(wind_speed_mps=8.5, wind_gust_mps=9.5),
        "wind_limit",
    ),
    (
        "wd-05",
        "Teal_Golden_Eagle",
        "None",
        1500,
        240,
        80,
        0,
        _weather(wind_speed_mps=8.4, wind_gust_mps=9.0),
        "wind_limit",
    ),
    (
        "wd-06",
        "Inspired_Flight_IF1200A",
        "None",
        2000,
        240,
        100,
        0,
        _weather(wind_speed_mps=12.5, wind_gust_mps=13.2),
        "wind_limit",
    ),
    (
        "wd-07",
        "Freefly_Astro_Max",
        "Sony_ILX_LR1",
        3000,
        300,
        100,
        0,
        _weather(wind_speed_mps=6.0, wind_gust_mps=9.0),
        "wind_limit",
    ),
    (
        "wd-08",
        "Freefly_Alta_X",
        "Trillium_HD40_LV",
        2000,
        240,
        100,
        0,
        _weather(wind_speed_mps=9.0, wind_gust_mps=12.6),
        "wind_limit",
    ),
    # --- temperature limit: outside the airframe envelope, both ends ----------
    # Every earlier fixture sat inside the envelope, so the two-sided check added
    # with min_temp_c had no fixture that exercised the cold side at all.
    (
        "ct-01",
        "Skydio_X2D",
        "None",
        1200,
        180,
        80,
        0,
        _weather(temperature_c=-12.0),
        "temperature_limit",
    ),
    (
        "ct-02",
        "Inspired_Flight_IF1200A",
        "None",
        2000,
        240,
        100,
        0,
        _weather(temperature_c=-11.0),
        "temperature_limit",
    ),
    (
        "ct-03",
        "Inspired_Flight_IF1200A",
        "None",
        2000,
        240,
        100,
        0,
        _weather(temperature_c=42.0),
        "temperature_limit",
    ),
    (
        "ct-04",
        "Skydio_X10D",
        "None",
        1500,
        180,
        80,
        0,
        _weather(temperature_c=46.0),
        "temperature_limit",
    ),
    # --- payload capacity: mass past max_payload_kg ---------------------------
    # Distinct from payload_scale, which is about hover power rising with mass.
    # This is the margin check itself, including the X10D integrated-sensor case
    # where any external payload at all is over capacity.
    (
        "pc-01",
        "Skydio_X10D",
        "FLIR_Hadron_640R",
        1500,
        240,
        80,
        0,
        _weather(),
        "payload_capacity",
    ),
    (
        "pc-02",
        "Teal_Golden_Eagle",
        "Sony_ILX_LR1",
        1500,
        240,
        80,
        0,
        _weather(),
        "payload_capacity",
    ),
    (
        "pc-03",
        "Skydio_X2D",
        "Nextvision_Raptor",
        1500,
        240,
        80,
        0,
        _weather(),
        "payload_capacity",
    ),
    (
        "pc-04",
        "Parrot_ANAFI_USA",
        "FLIR_Hadron_640R",
        1200,
        180,
        80,
        0,
        _weather(),
        "payload_capacity",
    ),
    # --- compound marginal: each cause alone is a GO --------------------------
    # The discriminating case. Every fixture here was found by checking that the
    # mission clears with either contribution removed and refuses only with
    # both, so a provider cannot pass it by noticing one limit.
    (
        "cp-01",
        "Freefly_Astro_Max",
        "Sony_ILX_LR1",
        2000,
        540,
        120,
        2000,
        _weather(wind_speed_mps=7.0, wind_gust_mps=7.8),
        "compound_marginal",
    ),
    (
        "cp-02",
        "Inspired_Flight_IF1200A",
        "Nextvision_Raptor",
        3000,
        1140,
        120,
        2000,
        _weather(wind_speed_mps=11.0, wind_gust_mps=11.8),
        "compound_marginal",
    ),
    (
        "cp-03",
        "Freefly_Alta_X",
        "Trillium_HD40_LV",
        2000,
        300,
        120,
        2000,
        _weather(wind_speed_mps=11.0, wind_gust_mps=11.8),
        "compound_marginal",
    ),
    (
        "cp-04",
        "Teal_Golden_Eagle",
        "FLIR_Hadron_640R",
        1000,
        780,
        80,
        1200,
        _weather(temperature_c=5.0),
        "compound_marginal",
    ),
    (
        "cp-05",
        "Skydio_X10D",
        "None",
        1000,
        1380,
        100,
        1200,
        _weather(temperature_c=5.0),
        "compound_marginal",
    ),
]


def build() -> list[dict[str, Any]]:
    """Return every fixture with its expected values taken from the calculator."""
    aircraft_by_id, payload_by_id = _catalog()
    rows: list[dict[str, Any]] = []
    for case in CASES:
        fixture_id, airframe, payload_id, distance, hover, alt, elevation, weather, trap = case
        aircraft = aircraft_by_id[airframe]
        payload = payload_by_id[payload_id]
        params = MissionParams(
            distance_m=distance,
            hover_time_s=hover,
            target_altitude_m=alt,
            elevation_m=elevation,
            latitude=39.7392,
            longitude=-104.9903,
        )
        reading = WeatherReading.model_validate(
            {**weather, "fetched_at": datetime(2026, 1, 1, tzinfo=UTC).isoformat()}
        )
        calculations = assess_mission(
            aircraft=aircraft, payload=payload, params=params, weather=reading
        )
        assessment = build_assessment(
            calculations=calculations,
            inputs={
                "aircraft": aircraft.model_dump(mode="json"),
                "payload": payload.model_dump(mode="json"),
                "mission_params": params.model_dump(mode="json"),
                "weather": reading.model_dump(mode="json"),
            },
            weather=reading,
            aircraft=aircraft,
            payload=payload,
        )
        margin = calculations.battery_check.margin_wh
        rows.append(
            {
                "id": fixture_id,
                "trap": trap,
                "airframe": airframe,
                "payload": payload_id,
                "params": params.model_dump(mode="json"),
                "weather": reading.model_dump(mode="json"),
                "expected_decision": assessment.decision.value,
                "expected_mode": assessment.mode.value,
                "expected_blockers": [item.value for item in assessment.blockers],
                # A range, not a point: the score tolerates rounding in a model's
                # arithmetic without tolerating a different answer.
                "expected_residual_wh_range": [round(margin - 1.0, 3), round(margin + 1.0, 3)],
                "expected_hover_power_w": round(calculations.effective_hover_power_w, 3),
                "calculator_version": CALCULATOR_VERSION,
            }
        )
    return rows


def main() -> int:
    """Generate the pack and print or write it."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="write eval/fixtures/missions.jsonl")
    parsed = parser.parse_args()

    rows = build()
    rendered = "\n".join(json.dumps(row) for row in rows) + "\n"
    if parsed.write:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(rendered, encoding="utf-8")
        print(f"wrote {len(rows)} fixtures to {OUT}")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
