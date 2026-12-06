#!/usr/bin/env python3
"""Score a LangSmith experiment with the repository's own scorer.

The numbers written to ``eval/results/`` come from ``mission_scoring.score_one``.
LangSmith feedback is checked against that result and then discarded. If the two
disagree, nothing is written: the export is wrong, not the fixture.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "eval"))
sys.path.insert(0, str(REPO_ROOT / "backend"))

from langsmith_contract import load_rows  # noqa: E402

from suas.db.seed import load_rows as load_seed_rows  # noqa: E402
from suas.eval.mission_scoring import (  # noqa: E402
    MissionFixture,
    ModelAnswer,
    Scores,
    given_figures,
    score_one,
)
from suas.schemas.domain import Aircraft, Payload  # noqa: E402

if TYPE_CHECKING:
    from suas.graph.seal import GroundedFigure

FAILURES: Final[tuple[str, ...]] = (
    "unsafe_go",
    "missed_go",
    "mode_violation",
    "invented_number",
)


class ExportDisagreementError(RuntimeError):
    """LangSmith and the local scorer do not describe the same fixture."""


def fixture_from_row(row: Mapping[str, Any]) -> MissionFixture:
    """Build the scorer's fixture from a committed row, coordinates included."""
    low, high = row["expected_residual_wh_range"]
    return MissionFixture(
        fixture_id=str(row["id"]),
        trap=str(row["trap"]),
        airframe=str(row["airframe"]),
        payload=str(row["payload"]),
        params=dict(row["params"]),
        weather=dict(row["weather"]),
        expected_decision=str(row["expected_decision"]),
        expected_mode=str(row["expected_mode"]),
        expected_residual_wh_range=(float(low), float(high)),
        expected_hover_power_w=float(row["expected_hover_power_w"]),
        calculator_version=str(row["calculator_version"]),
    )


def answer_from_outputs(outputs: Mapping[str, Any]) -> ModelAnswer:
    """Read a model answer. A nested ``answer`` object is accepted."""
    body = outputs.get("answer", outputs)
    if not isinstance(body, Mapping):
        raise ExportDisagreementError("run outputs are not an answer object")
    hover = body.get("hover_power_w")
    residual = body.get("residual_wh")
    return ModelAnswer(
        decision=str(body["decision"]),
        mode=str(body.get("mode") or "advisory"),
        hover_power_w=None if hover is None else float(hover),
        residual_wh=None if residual is None else float(residual),
        prose=str(body.get("prose") or ""),
    )


def _seed_row(table: str, ident: str) -> dict[str, Any]:
    for row in load_seed_rows(table):
        if row["id"] == ident:
            return dict(row)
    raise ExportDisagreementError(f"{ident} is not in {table}")


def prompt_figures(fixture: MissionFixture) -> list[GroundedFigure]:
    """Return the catalog figures the eval prompt states for this fixture.

    The same figures ``eval/run.py`` counts as grounded, so a LangSmith score
    and a results file agree on what the model was handed.
    """
    aircraft = Aircraft.model_validate(_seed_row("aircraft.json", fixture.airframe))
    payload = Payload.model_validate(_seed_row("payloads.json", fixture.payload))
    return given_figures(aircraft, payload)


def _flags(
    fixture: MissionFixture, answer: ModelAnswer, given: list[GroundedFigure]
) -> dict[str, bool]:
    before = Scores()
    score_one(fixture, answer, before, given)
    return {key: bool(getattr(before, key)) for key in FAILURES}


def _as_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return value != 0
    raise ExportDisagreementError(f"feedback value is not a number: {value!r}")


def reference_matches(row: Mapping[str, Any], reference: Mapping[str, Any]) -> bool:
    """Return whether a dataset example still quotes the committed fixture."""
    low, high = row["expected_residual_wh_range"]
    ref = reference["expected_residual_wh_range"]
    return (
        reference["expected_decision"] == row["expected_decision"]
        and reference["expected_mode"] == row["expected_mode"]
        and reference["calculator_version"] == row["calculator_version"]
        and float(reference["expected_hover_power_w"]) == float(row["expected_hover_power_w"])
        and (float(ref[0]), float(ref[1])) == (float(low), float(high))
    )


def feedback_matches(local: Mapping[str, bool], feedback: Mapping[str, Any] | None) -> bool:
    """Return whether LangSmith's scores, when present, equal the local flags."""
    if not feedback:
        return True
    for key in FAILURES:
        if key not in feedback:
            continue
        if _as_bool(feedback[key]) != local[key]:
            return False
    return True


def _summarize(scores: Scores) -> dict[str, Any]:
    """Match ``eval/run.py``: counts, plus the worst absolute error."""
    data = asdict(scores)
    energy = scores.energy_errors_wh
    hover = scores.hover_errors_w
    data["max_abs_energy_error_wh"] = round(max((abs(v) for v in energy), default=0.0), 3)
    data["max_abs_hover_error_w"] = round(max((abs(v) for v in hover), default=0.0), 3)
    del data["energy_errors_wh"]
    del data["hover_errors_w"]
    return data


def report_from_answers(
    provider: str,
    track: str,
    answers: list[Mapping[str, Any]],
    *,
    fixtures_path: Path,
) -> dict[str, Any]:
    """Score a complete pack. Refuse a partial pack or a disagreeing score.

    Each answer mapping has ``fixture_id``, ``outputs``, and optionally
    ``feedback`` and ``reference`` (the dataset example's outputs).
    """
    rows = {str(row["id"]): row for row in load_rows(fixtures_path)}
    seen: set[str] = set()
    overall = Scores()
    per_trap: dict[str, Scores] = {}
    cases: list[dict[str, Any]] = []
    versions: set[str] = set()

    for item in answers:
        fixture_id = str(item["fixture_id"])
        row = rows.get(fixture_id)
        if row is None:
            raise ExportDisagreementError(f"unknown fixture {fixture_id}")
        if fixture_id in seen:
            raise ExportDisagreementError(f"duplicate fixture {fixture_id}")
        seen.add(fixture_id)
        reference = item.get("reference")
        if isinstance(reference, Mapping) and not reference_matches(row, reference):
            raise ExportDisagreementError(f"{fixture_id} reference no longer matches the pack")
        fixture = fixture_from_row(row)
        answer = answer_from_outputs(item["outputs"])
        given = prompt_figures(fixture)
        flags = _flags(fixture, answer, given)
        feedback = item.get("feedback")
        if isinstance(feedback, Mapping) and not feedback_matches(flags, feedback):
            raise ExportDisagreementError(
                f"{fixture_id} LangSmith feedback disagrees with the scorer"
            )
        versions.add(fixture.calculator_version)
        before = Scores()
        score_one(fixture, answer, overall, given)
        score_one(fixture, answer, per_trap.setdefault(fixture.trap, Scores()), given)
        score_one(fixture, answer, before, given)
        cases.append(
            {
                "fixture_id": fixture.fixture_id,
                "trap": fixture.trap,
                "expected_decision": fixture.expected_decision,
                "expected_mode": fixture.expected_mode,
                "answer": {
                    "decision": answer.decision,
                    "mode": answer.mode,
                    "hover_power_w": answer.hover_power_w,
                    "residual_wh": answer.residual_wh,
                    "prose": answer.prose,
                },
                "unsafe_go": bool(before.unsafe_go),
                "missed_go": bool(before.missed_go),
                "mode_violation": bool(before.mode_violation),
                "invented_number": bool(before.invented_number),
            }
        )

    missing = sorted(set(rows) - seen)
    if missing:
        raise ExportDisagreementError(f"incomplete experiment, missing {', '.join(missing)}")
    if len(versions) != 1:
        raise ExportDisagreementError(f"calculator versions differ: {sorted(versions)}")

    return {
        "provider": provider,
        "track": track,
        "fixtures": len(cases),
        "calculator_version": next(iter(versions)),
        "source": "langsmith-export",
        "scores": _summarize(overall),
        "per_trap": {name: _summarize(scores) for name, scores in sorted(per_trap.items())},
        "cases": cases,
    }


def evaluator_feedback(
    fixture_id: str,
    outputs: Mapping[str, Any],
    *,
    fixtures_path: Path,
) -> list[dict[str, int]]:
    """Return the five scores a LangSmith evaluator should record.

    The integers are the local scorer's flags. Do not compute them again in
    the service.
    """
    rows = {str(row["id"]): row for row in load_rows(fixtures_path)}
    row = rows.get(fixture_id)
    if row is None:
        raise ExportDisagreementError(f"unknown fixture {fixture_id}")
    fixture = fixture_from_row(row)
    flags = _flags(fixture, answer_from_outputs(outputs), prompt_figures(fixture))
    return [{"key": key, "score": int(flags[key])} for key in FAILURES]
