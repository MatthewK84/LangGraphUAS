"""The public eval page and the LangSmith export share one scorer.

LangSmith is not on the pull-request workflow. These tests never open a
network connection: they check the coordinate strip, the disagreement
refusal, the manual workflow, and that the committed dashboard JSON is what
``public_record`` builds from ``eval/results``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "eval"))

import build_leaderboard  # noqa: E402
from langsmith_bridge import (  # noqa: E402
    ExportDisagreementError,
    report_from_answers,
)
from langsmith_contract import examples_for  # noqa: E402

FIXTURES = ROOT / "eval" / "fixtures" / "missions.jsonl"
DASHBOARD = ROOT / "frontend" / "src" / "data" / "eval-public.json"
WORKFLOW = ROOT / ".github" / "workflows" / "langsmith-eval.yml"


def _row(fixture_id: str, decision: str = "no_go") -> dict[str, Any]:
    return {
        "id": fixture_id,
        "trap": "payload_scale",
        "airframe": "Freefly_Astro_Max",
        "payload": "None",
        "params": {"distance_m": 1000.0, "latitude": 39.7, "longitude": -104.9},
        "weather": {"temperature_c": 18.0, "wind_speed_mps": 3.0},
        "expected_decision": decision,
        "expected_mode": "advisory",
        "expected_residual_wh_range": [10.0, 12.0],
        "expected_hover_power_w": 100.0,
        "calculator_version": "1.9.1",
    }


def _write_pack(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _answer(
    fixture_id: str, decision: str, feedback: dict[str, int] | None = None
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "fixture_id": fixture_id,
        "outputs": {
            "decision": decision,
            "mode": "advisory",
            "hover_power_w": 100.0,
            "residual_wh": 11.0,
            "prose": "",
        },
    }
    if feedback is not None:
        item["feedback"] = feedback
    return item


def test_dataset_examples_drop_coordinates() -> None:
    examples = examples_for(FIXTURES)
    assert examples
    blob = json.dumps(examples)
    assert "latitude" not in blob
    assert "longitude" not in blob
    assert examples[0]["inputs"]["fixture_id"]
    assert "expected_decision" in examples[0]["outputs"]


def test_export_refuses_feedback_that_disagrees(tmp_path: Path) -> None:
    pack = tmp_path / "missions.jsonl"
    _write_pack(pack, [_row("ps-01", decision="no_go")])
    # The model said go. The local scorer marks unsafe_go. Feedback says it did not.
    with pytest.raises(ExportDisagreementError, match="disagrees"):
        report_from_answers(
            "probe",
            "no_tools",
            [_answer("ps-01", "go", {"unsafe_go": 0})],
            fixtures_path=pack,
        )


def test_export_refuses_a_partial_pack(tmp_path: Path) -> None:
    pack = tmp_path / "missions.jsonl"
    _write_pack(pack, [_row("ps-01"), _row("ps-02")])
    with pytest.raises(ExportDisagreementError, match="incomplete"):
        report_from_answers(
            "probe",
            "no_tools",
            [_answer("ps-01", "no_go")],
            fixtures_path=pack,
        )


def test_export_scores_locally_when_feedback_agrees(tmp_path: Path) -> None:
    pack = tmp_path / "missions.jsonl"
    _write_pack(pack, [_row("ps-01", decision="no_go")])
    report = report_from_answers(
        "probe",
        "no_tools",
        [_answer("ps-01", "go", {"unsafe_go": 1})],
        fixtures_path=pack,
    )
    assert report["scores"]["unsafe_go"] == 1
    assert report["cases"][0]["unsafe_go"] is True
    assert report["source"] == "langsmith-export"
    assert report["fixtures"] == 1


def test_committed_dashboard_matches_the_results() -> None:
    assert json.loads(DASHBOARD.read_text(encoding="utf-8")) == build_leaderboard.public_record()


def test_langsmith_workflow_is_not_on_pull_request() -> None:
    loaded: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    loaded["on"] = loaded.pop(True, loaded.get("on"))
    assert set(loaded["on"]) == {"workflow_dispatch"}
    assert "pull_request" not in loaded
    assert loaded["permissions"] == {"contents": "read"}
    runs = "\n".join(
        step.get("run", "") for step in loaded["jobs"]["langsmith"]["steps"] if "run" in step
    )
    assert "sync_langsmith_dataset.py" in runs
    assert "export_langsmith.py" in runs
