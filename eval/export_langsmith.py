#!/usr/bin/env python3
"""Write one LangSmith experiment back into ``eval/results``.

The file is the schema ``eval/build_leaderboard.py`` already reads. Scores are
recomputed locally. Feedback that disagrees aborts the write. Manual, same as
the dataset sync: pull-request CI does not run this.

    python3 eval/export_langsmith.py --experiment qwen2.5-7b-instruct.no_tools
    python3 eval/export_langsmith.py --experiment qwen2.5-7b-instruct.no_tools --write

The experiment name is ``{provider}.{track}``, optionally followed by the
``-suffix`` that ``langsmith.evaluate`` appends (``eval/langsmith_experiment.py``
creates experiments named that way). Run outputs are the model
answer (``decision``, ``mode``, ``hover_power_w``, ``residual_wh``, ``prose``).
Run inputs carry ``fixture_id``.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from langsmith_bridge import ExportDisagreementError, report_from_answers  # noqa: E402
from langsmith_contract import client_from_env  # noqa: E402
from openai_provider import TRACKS  # noqa: E402

FIXTURES = ROOT / "fixtures" / "missions.jsonl"
RESULTS = ROOT / "results"


def _feedback(stats: object) -> dict[str, Any]:
    if not isinstance(stats, dict):
        return {}
    found: dict[str, Any] = {}
    for key, value in stats.items():
        if isinstance(value, dict) and "avg" in value:
            found[str(key)] = value["avg"]
        elif isinstance(value, int | float):
            found[str(key)] = value
    return found


def runs_from_client(client: Any, experiment: str) -> list[dict[str, Any]]:
    """Read root runs. Reference outputs are loaded when the run cites an example."""
    examples: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []
    for run in client.list_runs(project_name=experiment, is_root=True):
        inputs = run.inputs or {}
        fixture_id = inputs.get("fixture_id")
        if not fixture_id:
            raise ExportDisagreementError(f"run {run.id} has no fixture_id")
        reference = None
        example_id = getattr(run, "reference_example_id", None)
        if example_id:
            if example_id not in examples:
                examples[example_id] = client.read_example(example_id)
            reference = examples[example_id].outputs
        rows.append(
            {
                "fixture_id": str(fixture_id),
                "outputs": run.outputs or {},
                "feedback": _feedback(getattr(run, "feedback_stats", None)),
                "reference": reference,
            }
        )
    return rows


def split_experiment(name: str) -> tuple[str, str]:
    """Return ``(provider, track)``. A ``-suffix`` added by ``evaluate`` is dropped."""
    provider, separator, rest = name.rpartition(".")
    track = rest.partition("-")[0]
    if not separator or track not in TRACKS:
        raise SystemExit(
            f"experiment name must be {{provider}}.{{track}}[-suffix] with track in {TRACKS}"
        )
    return provider, track


def main() -> int:
    """Score the named experiment and, with --write, store the report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", required=True, help="{provider}.{track}")
    parser.add_argument("--write", action="store_true", help="write eval/results/<date>/")
    parsed = parser.parse_args()
    provider, track = split_experiment(parsed.experiment)
    try:
        report = report_from_answers(
            provider,
            track,
            runs_from_client(client_from_env(), parsed.experiment),
            fixtures_path=FIXTURES,
        )
    except ExportDisagreementError as exc:
        raise SystemExit(f"not written: {exc}") from exc
    text = json.dumps(report, indent=2) + "\n"
    if not parsed.write:
        print(text, end="")  # noqa: T201
        return 0
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    destination = RESULTS / day / f"{provider}.{track}.json"
    if destination.exists():
        raise SystemExit(f"refusing to overwrite {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(text, encoding="utf-8")
    print(f"wrote {destination}")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
