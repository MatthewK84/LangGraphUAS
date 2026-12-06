#!/usr/bin/env python3
"""Re-score committed results files from the replies they already store.

A scorer fix should not need a model re-run: every case record keeps the
published answer, the pre-seal proposal, the raw reply and the seal's verdict.
This replays those records through ``run.run_provider`` unchanged, so a
re-scored file is built by exactly the code that builds a fresh one. The
``run`` block and ``wall_time_s`` are carried over, because they describe the
original run, not the replay.

    python3 eval/rescore.py --dir eval/results/2026-12-05            # check
    python3 eval/rescore.py --dir eval/results/2026-12-05 --write    # rewrite

Without ``--write`` it exits 1 if any file would change. A file that changes is
written with a ``rescored`` block naming the date and why.
"""

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

sys.path.insert(0, str(Path(__file__).resolve().parent))

from run import load_fixtures, run_provider

from suas.eval.mission_scoring import MissionFixture, ModelAnswer

CARRIED: Final[tuple[str, ...]] = ("run", "rescored")
RESCORE_NOTE: Final[str] = (
    "Re-scored from the stored replies with eval/rescore.py after #264, which counts "
    "a figure the prompt gave the model as grounded, reads a minus sign as part of "
    "the number, and accepts a km or minutes restatement only when it is exact. "
    "Replies, run, wall_time_s and the seal's recorded verdicts are unchanged."
)


class ReplayProvider:
    """Answer each fixture with the case a results file already recorded."""

    def __init__(self, report: dict[str, Any]) -> None:
        self.name: str = str(report["provider"])
        self.track: str = str(report["track"])
        self._cases: dict[str, dict[str, Any]] = {
            str(case["fixture_id"]): case for case in report["cases"]
        }
        self.last_raw: str | None = None
        self.last_tool_results: list[dict[str, Any]] = []
        self.last_disagreements: list[dict[str, Any]] = []
        self.last_narrative_source: str | None = None
        self.last_ungrounded: list[str] = []
        self.last_narrative_reason: str | None = None
        self.last_model_answer: ModelAnswer | None = None

    def answer(self, fixture: MissionFixture) -> ModelAnswer:
        """Return the stored answer and expose the stored side records."""
        case = self._cases[fixture.fixture_id]
        self.last_raw = case.get("raw")
        self.last_tool_results = list(case.get("tool_results") or [])
        self.last_disagreements = list(case.get("disagreements") or [])
        self.last_narrative_source = case.get("narrative_source")
        self.last_ungrounded = list(case.get("ungrounded_numerics") or [])
        self.last_narrative_reason = case.get("narrative_reason")
        proposal = case.get("model_answer")
        self.last_model_answer = None if proposal is None else ModelAnswer(**proposal)
        return ModelAnswer(**case["answer"])


def fixtures_for(report: dict[str, Any], pack: dict[str, MissionFixture]) -> list[MissionFixture]:
    """Return the fixtures a report scored, in the order it scored them."""
    missing = [case["fixture_id"] for case in report["cases"] if case["fixture_id"] not in pack]
    if missing:
        raise SystemExit(f"{report['provider']}.{report['track']}: not in the pack: {missing}")
    return [pack[case["fixture_id"]] for case in report["cases"]]


def replay(report: dict[str, Any], pack: dict[str, MissionFixture]) -> dict[str, Any]:
    """Return the report rebuilt from its own cases by today's scorer."""
    rebuilt = run_provider(ReplayProvider(report), fixtures_for(report, pack))
    rebuilt["wall_time_s"] = report["wall_time_s"]
    for key in CARRIED:
        if key in report:
            rebuilt[key] = report[key]
    return rebuilt


def _without_note(report: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in report.items() if key != "rescored"}


def rescore_text(text: str, pack: dict[str, MissionFixture], stamp: str) -> str:
    """Return the file text re-scored, or the same text if nothing moved."""
    original: dict[str, Any] = json.loads(text)
    rebuilt = replay(original, pack)
    if _without_note(rebuilt) == _without_note(original):
        return text
    rebuilt["rescored"] = {"date": stamp, "note": RESCORE_NOTE}
    return json.dumps(rebuilt, indent=2) + "\n"


def _emit(text: str) -> None:
    print(text)  # noqa: T201


def main() -> int:
    """Check or rewrite every results file in one directory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True, help="a results directory")
    parser.add_argument("--write", action="store_true", help="rewrite files that change")
    parsed = parser.parse_args()
    paths = sorted(parsed.dir.glob("*.json"))
    if not paths:
        raise SystemExit(f"no results files in {parsed.dir}")
    pack = {fixture.fixture_id: fixture for fixture in load_fixtures()}
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    changed = 0
    for path in paths:
        text = path.read_text(encoding="utf-8")
        updated = rescore_text(text, pack, stamp)
        if updated == text:
            _emit(f"unchanged {path.name}")
            continue
        changed += 1
        if parsed.write:
            path.write_text(updated, encoding="utf-8")
        _emit(f"{'rewrote' if parsed.write else 'would change'} {path.name}")
    return 1 if changed and not parsed.write else 0


if __name__ == "__main__":
    raise SystemExit(main())
