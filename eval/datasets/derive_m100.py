#!/usr/bin/env python3
"""Derive one row per flight from the CMU Matrice 100 record.

Workstation only, after ``fetch.py cmu_m100_delivery``. Reads the cached
``parameters.csv`` and ``flights.zip`` (checked against their pins first), and
writes ``eval/datasets/derived/m100_flights.csv``: the committed table the
reality-check track scores, so CI never needs the 41 MB download.

    python3 -I eval/datasets/fetch.py cmu_m100_delivery
    python3 -I eval/datasets/derive_m100.py

Then put the printed SHA-256 into the manifest's ``derived`` entry. The zip is
read in memory and never extracted, member names are matched against a fixed
pattern, and member sizes are capped, so a hostile archive cannot write outside
the cache or exhaust memory. The measurement rules live in
``suas.eval.flight_energy``; this script only parses and formats.
"""

import argparse
import csv
import hashlib
import io
import math
import re
import sys
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent.parent
DATASETS_DIR: Final[Path] = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(DATASETS_DIR))

from fetch import CACHE_DIR, MANIFEST, load_dataset, matches_pin, pinned_files  # noqa: E402

from suas.errors import EvalDataError  # noqa: E402
from suas.eval.flight_energy import (  # noqa: E402
    FlightSummary,
    Phase,
    TelemetrySample,
    summarize_flight,
    world_velocity,
)

DATASET_ID: Final[str] = "cmu_m100_delivery"
DERIVED: Final[Path] = DATASETS_DIR / "derived" / "m100_flights.csv"

_MEMBER: Final[re.Pattern[str]] = re.compile(r"^flights/(\d{1,4})\.csv$")
_MAX_MEMBER_BYTES: Final[int] = 8 * 1024 * 1024

COLUMNS: Final[tuple[str, ...]] = (
    "flight",
    "route",
    "payload_g",
    "commanded_speed_mps",
    "commanded_altitude_m",
    "date",
    "local_time",
    "ground_elevation_m",
    "motor_on_s",
    "energy_wh",
    "distance_m",
    "legs",
    "climb_s",
    "cruise_s",
    "hover_s",
    "descent_s",
    "transition_s",
    "ground_s",
    "cruise_power_w",
    "cruise_intervals",
    "hover_power_w",
    "hover_intervals",
    "surface_wind_mps",
    "pre_arm_samples",
    "sample_count",
    "max_gap_s",
)


def _number(row: Mapping[str, str], key: str) -> float:
    """Return a finite float from a CSV cell, or raise naming the cell."""
    try:
        value: float = float(row[key])
    except (KeyError, ValueError) as exc:
        raise EvalDataError(f"bad or missing {key!r}: {row.get(key)!r}") from exc
    if not math.isfinite(value):
        raise EvalDataError(f"non-finite {key!r}: {row[key]!r}")
    return value


def _sample(row: Mapping[str, str]) -> TelemetrySample:
    """Return one reading, its body-frame velocity rotated into the world frame."""
    east, north, up = world_velocity(
        (_number(row, "velocity_x"), _number(row, "velocity_y"), _number(row, "velocity_z")),
        (
            _number(row, "orientation_x"),
            _number(row, "orientation_y"),
            _number(row, "orientation_z"),
            _number(row, "orientation_w"),
        ),
    )
    return TelemetrySample(
        time_s=_number(row, "time"),
        voltage_v=_number(row, "battery_voltage"),
        current_a=_number(row, "battery_current"),
        altitude_m=_number(row, "position_z"),
        east_mps=east,
        north_mps=north,
        up_mps=up,
        wind_mps=_number(row, "wind_speed"),
    )


def _read_member(archive: zipfile.ZipFile, flight: int) -> list[TelemetrySample]:
    """Return one flight's readings from the archive, without extracting it."""
    name: str = f"flights/{flight}.csv"
    try:
        info: zipfile.ZipInfo = archive.getinfo(name)
    except KeyError as exc:
        raise EvalDataError(f"{name} is listed in parameters.csv but not in the archive") from exc
    if not _MEMBER.match(info.filename) or info.file_size > _MAX_MEMBER_BYTES:
        raise EvalDataError(f"{name} has an unexpected name or size ({info.file_size} bytes)")
    text: str = archive.read(info).decode("utf-8")
    return [_sample(row) for row in csv.DictReader(io.StringIO(text))]


def _fmt(value: float | int | None, places: int) -> str:
    """Return a fixed-precision cell, or empty for a missing value."""
    if value is None:
        return ""
    if isinstance(value, int):
        return str(value)
    return f"{value:.{places}f}"


def _commanded_altitude(raw: str) -> str:
    """Return a single programmed altitude, or empty for a stepped profile."""
    return raw if raw.isdigit() else ""


def _measured_cells(summary: FlightSummary | None) -> dict[str, str]:
    """Return the measured columns for one flight, empty when motors never ran."""
    if summary is None:
        return {}
    phases = summary.phases
    return {
        "ground_elevation_m": _fmt(summary.ground_elevation_m, 2),
        "motor_on_s": _fmt(summary.motor_on_s, 2),
        "energy_wh": _fmt(summary.energy_wh, 4),
        "distance_m": _fmt(summary.distance_m, 1),
        "legs": _fmt(summary.legs, 0),
        "climb_s": _fmt(phases[Phase.CLIMB].seconds, 2),
        "cruise_s": _fmt(phases[Phase.CRUISE].seconds, 2),
        "hover_s": _fmt(phases[Phase.HOVER].seconds, 2),
        "descent_s": _fmt(phases[Phase.DESCENT].seconds, 2),
        "transition_s": _fmt(phases[Phase.TRANSITION].seconds, 2),
        "ground_s": _fmt(phases[Phase.GROUND].seconds, 2),
        "cruise_power_w": _fmt(phases[Phase.CRUISE].mean_power_w(), 2),
        "cruise_intervals": _fmt(phases[Phase.CRUISE].intervals, 0),
        "hover_power_w": _fmt(phases[Phase.HOVER].mean_power_w(), 2),
        "hover_intervals": _fmt(phases[Phase.HOVER].intervals, 0),
        "surface_wind_mps": _fmt(summary.surface_wind_mps, 2),
        "pre_arm_samples": _fmt(summary.pre_arm_samples, 0),
        "sample_count": _fmt(summary.sample_count, 0),
        "max_gap_s": _fmt(summary.max_gap_s, 2),
    }


def derive_rows(
    parameters: Sequence[Mapping[str, str]], archive: zipfile.ZipFile
) -> list[dict[str, str]]:
    """Return one output row per flight in ``parameters``, sorted by flight."""
    rows: list[dict[str, str]] = []
    for params in parameters:
        flight: int = int(_number(params, "flight"))
        summary: FlightSummary | None = summarize_flight(_read_member(archive, flight))
        row: dict[str, str] = dict.fromkeys(COLUMNS, "")
        row.update(
            {
                "flight": str(flight),
                "route": params["route"],
                "payload_g": _fmt(_number(params, "payload"), 0),
                "commanded_speed_mps": _fmt(_number(params, "speed"), 1),
                "commanded_altitude_m": _commanded_altitude(params["altitude"]),
                "date": params["date"],
                "local_time": params["local_time"],
            }
        )
        row.update(_measured_cells(summary))
        rows.append(row)
    return sorted(rows, key=lambda r: int(r["flight"]))


def _verified_cache(cache: Path) -> tuple[Path, Path]:
    """Return the parameters and archive paths after checking both against their pins."""
    pins = {p.name: p for p in pinned_files(load_dataset(MANIFEST, DATASET_ID))}
    for name in ("parameters.csv", "flights.zip"):
        if not matches_pin(cache / name, pins[name]):
            raise EvalDataError(
                f"{cache / name} is missing or does not match its pin; run fetch.py"
            )
    return cache / "parameters.csv", cache / "flights.zip"


def write_table(rows: Sequence[Mapping[str, str]], out: Path) -> str:
    """Write the derived table and return its SHA-256."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    data: bytes = buffer.getvalue().encode("utf-8")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _emit(text: str, *, error: bool = False) -> None:
    """Write one line to stdout, or stderr for a failure."""
    print(text, file=sys.stderr if error else sys.stdout)


def main() -> int:
    """Derive the table and print its path and SHA-256."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=CACHE_DIR / DATASET_ID)
    parser.add_argument("--out", type=Path, default=DERIVED)
    parsed = parser.parse_args()
    try:
        parameters_path, archive_path = _verified_cache(parsed.cache)
        with parameters_path.open(encoding="utf-8", newline="") as handle:
            parameters = list(csv.DictReader(handle))
        with zipfile.ZipFile(archive_path) as archive:
            rows = derive_rows(parameters, archive)
    except EvalDataError as exc:
        _emit(f"derive failed: {exc}", error=True)
        return 1
    digest: str = write_table(rows, parsed.out)
    _emit(f"wrote {len(rows)} flights to {parsed.out}")
    _emit(f"sha256 {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
