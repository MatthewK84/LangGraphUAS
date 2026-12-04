#!/usr/bin/env python3
"""Score the calculator's energy figure against measured flights.

Offline. Reads the committed derived table (eval/datasets/derived/), refuses it
unless its SHA-256 matches the pin in eval/datasets/manifest.json, and runs every
held-out flight through ``assess_mission``. See eval/REALITY.md for what this
measures and what it cannot.

    python3 eval/reality_check.py              # markdown summary
    python3 eval/reality_check.py --json       # the full report
    python3 eval/reality_check.py --write      # also write eval/reality/<date>/ and the baseline

Report-only: no finding fails it. A missing table, a hash mismatch, or a row
that does not parse does, so an empty run cannot pass as a clean one.
Refreshing the baseline is a deliberate act: --write, then a commit whose
message says why the numbers moved.
"""

import argparse
import csv
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from suas.errors import EvalDataError  # noqa: E402
from suas.eval.reality import DATASET_ID, build_report, parse_flight  # noqa: E402

EVAL_DIR: Final[Path] = REPO_ROOT / "eval"
MANIFEST: Final[Path] = EVAL_DIR / "datasets" / "manifest.json"
DERIVED: Final[Path] = EVAL_DIR / "datasets" / "derived" / "m100_flights.csv"
# Not eval/results/: build_leaderboard.py reads every day there as mission-pack runs.
RESULTS_DIR: Final[Path] = EVAL_DIR / "reality"
BASELINE: Final[Path] = EVAL_DIR / "baselines" / "reality.json"
RESULT_NAME: Final[str] = "m100.json"


def pinned_derived_sha256(manifest: Path, derived: Path, root: Path) -> str:
    """Return the SHA-256 the manifest pins for a derived table under ``root``."""
    raw: dict[str, object] = json.loads(manifest.read_text(encoding="utf-8"))
    relative: str = derived.relative_to(root).as_posix()
    datasets: object = raw.get("datasets")
    entries: list[object] = datasets if isinstance(datasets, list) else []
    for dataset in entries:
        if not isinstance(dataset, dict) or dataset.get("id") != DATASET_ID:
            continue
        for item in dataset.get("derived", []):
            if isinstance(item, dict) and item.get("path") == relative:
                return str(item["sha256"])
    raise EvalDataError(f"{relative} has no pinned sha256 in {manifest}")


def load_report(
    manifest: Path = MANIFEST, derived: Path = DERIVED, root: Path = REPO_ROOT
) -> dict[str, object]:
    """Return the report, after checking the derived table against its pin."""
    try:
        data: bytes = derived.read_bytes()
    except OSError as exc:
        raise EvalDataError(f"cannot read {derived}: {exc}") from exc
    digest: str = hashlib.sha256(data).hexdigest()
    pinned: str = pinned_derived_sha256(manifest, derived, root)
    if digest != pinned:
        raise EvalDataError(f"{derived.name} sha256 {digest} does not match the pin {pinned}")
    rows = csv.DictReader(data.decode("utf-8").splitlines())
    return build_report([parse_flight(row) for row in rows], derived_sha256=digest)


def _pct(value: object) -> str:
    """Return a percentage cell."""
    return f"{float(str(value)):+.1f}%" if value is not None else "n/a"


def _rate(interval: object) -> str:
    """Return ``count/n (rate, 95% CI low to high)`` for an interval cell."""
    if not isinstance(interval, dict):
        return "n/a"
    low, high = interval["ci95"]
    return f"{interval['count']}/{interval['n']} [{low:.3f}, {high:.3f}]"


def _mapping(value: object, key: str) -> dict[str, Any]:
    """Return ``value[key]`` as a mapping, or raise naming the key."""
    item: object = value.get(key) if isinstance(value, dict) else None
    if not isinstance(item, dict):
        raise EvalDataError(f"report has no {key!r} section")
    return item


def _summary_rows(wind_inputs: dict[str, Any]) -> list[str]:
    """Return one table row per wind input and flight set."""
    rows: list[str] = []
    for wind in wind_inputs:
        for name in ("held_out", "in_sample"):
            s: dict[str, Any] = _mapping(_mapping(wind_inputs, wind), name)
            rows.append(
                f"| {wind} | {name} | {s['n']} | {_pct(s['bias_pct'])} | "
                f"{s['mean_abs_pct']:.1f}% | {s['p95_abs_pct']:.1f}% | "
                f"{_rate(s['underpredicted'])} | "
                f"{s['required_reserve_p95_pct']:.1f}% / {s['required_reserve_max_pct']:.1f}% | "
                f"{_rate(s['reserve_exceeded'])} |"
            )
    return rows


def _speed_line(section: dict[str, Any]) -> str:
    """Return held-out bias and reserve breaches by commanded speed."""
    cells: list[str] = [
        f"{speed} m/s {_pct(s['bias_pct'])} ({s['reserve_exceeded']['count']}/{s['n']} over)"
        for speed, s in _mapping(section, "held_out_by_speed_mps").items()
    ]
    return "Held-out bias by commanded speed, calm: " + ", ".join(cells) + "."


def render_markdown(report: dict[str, object]) -> str:
    """Return the summary a reader sees first."""
    calibration = _mapping(report, "calibration")
    exponent = _mapping(report, "mass_exponent")
    wind_inputs = _mapping(report, "wind_inputs")
    calm = _mapping(wind_inputs, "calm")
    split = _mapping(calm, "held_out_time_and_power")
    lines: list[str] = [
        "## Reality check: calculator energy vs measured flights",
        "",
        f"Dataset `{report['dataset']}` (CC BY 4.0), calculator {report['calculator_version']}, "
        f"reserve {report['reserve_percent']}%. Calibrated unladen: hover "
        f"{calibration['hover_power_w']} W, cruise {calibration['cruise_power_w']} W "
        "(ISA sea level). Negative bias means the calculator under-predicted.",
        "",
        "| Wind input | Set | n | Bias | Mean abs | p95 abs | Under-predicted | "
        "Reserve needed p95 / max | Over 20% reserve |",
        "|---|---|---|---|---|---|---|---|---|",
        *_summary_rows(wind_inputs),
        "",
        _speed_line(calm),
        "",
        f"Held-out, calm: measured flight time is {split['median_time_ratio']}x the "
        f"profile's (median) and mean power {split['median_power_ratio']}x its prediction.",
        "",
        f"Fitted mass exponent (model {exponent['model']}): cruise "
        f"{exponent['cruise_pooled']}, waypoint hover {exponent['hover_pooled']}, over "
        f"{exponent['mass_range_kg'][0]} to {exponent['mass_range_kg'][1]} kg.",
    ]
    return "\n".join(lines) + "\n"


def _emit(text: str, *, error: bool = False) -> None:
    """Write text to stdout, or stderr for a failure."""
    print(text, end="", file=sys.stderr if error else sys.stdout)


def _write(report: dict[str, object], date: str) -> list[Path]:
    """Write the dated result and the baseline; return both paths."""
    rendered: str = json.dumps(report, indent=2) + "\n"
    targets: list[Path] = [RESULTS_DIR / date / RESULT_NAME, BASELINE]
    for target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8")
    return targets


def main() -> int:
    """Run the reality check and print or write the report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print the full JSON report")
    parser.add_argument("--write", action="store_true", help="write reality/<date>/ and baseline")
    parser.add_argument("--date", default=datetime.now(UTC).date().isoformat())
    parsed = parser.parse_args()
    try:
        report: dict[str, object] = load_report()
    except EvalDataError as exc:
        _emit(f"reality check failed: {exc}\n", error=True)
        return 1
    _emit(json.dumps(report, indent=2) + "\n" if parsed.json else render_markdown(report))
    if parsed.write:
        for path in _write(report, parsed.date):
            _emit(f"wrote {path.relative_to(REPO_ROOT)}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
