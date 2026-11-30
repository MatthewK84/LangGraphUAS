#!/usr/bin/env python3
"""Run one eval provider and track as a LangSmith experiment.

The experiment's target is the same provider ``eval/run.py`` runs, and its
evaluators call ``mission_scoring.score_one`` through ``langsmith_bridge``, so
LangSmith records the scores the local JSON results hold rather than a second
scorer's opinion. After the run every row is scored again locally; feedback
that disagrees aborts with ``ExportDisagreementError``.

Manual. Not part of pull-request CI. The key is ``SUAS_LANGSMITH_API_KEY``.
Sync the dataset first (``eval/sync_langsmith_dataset.py``), then:

    python3 eval/langsmith_experiment.py --provider oracle --track calculator_tool \\
        --commit "$(git rev-parse HEAD)" \\
        --expect eval/results/2026-11-29/oracle.calculator_tool.json

The dataset example carries no coordinates. The target looks the fixture up
in the committed pack by ``fixture_id`` and returns only the answer fields.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

ROOT: Final[Path] = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import run as eval_run  # noqa: E402
from langsmith_bridge import evaluator_feedback, report_from_answers  # noqa: E402
from langsmith_contract import client_from_env, dataset_name  # noqa: E402

FIXTURES: Final[Path] = ROOT / "fixtures" / "missions.jsonl"

# Experiment-level score name -> the column it reports in ``scores``.
SUMMARY_KEYS: Final[dict[str, str]] = {
    "total_unsafe_go": "unsafe_go",
    "total_missed_go": "missed_go",
    "total_mode_violation": "mode_violation",
    "total_invented_number": "invented_number",
    "max_abs_hover_error_w": "max_abs_hover_error_w",
    "max_abs_energy_error_wh": "max_abs_energy_error_wh",
}
COMPARED: Final[tuple[str, ...]] = tuple(SUMMARY_KEYS.values())

Target = Callable[[Mapping[str, Any]], dict[str, Any]]


def build_target(provider: str, track: str) -> Target:
    """Return a function from a dataset example's inputs to the provider's answer."""
    chosen = eval_run._select_providers(provider, track)[0]
    fixtures = {fixture.fixture_id: fixture for fixture in eval_run.load_fixtures()}

    def target(inputs: Mapping[str, Any]) -> dict[str, Any]:
        answer = chosen.answer(fixtures[str(inputs["fixture_id"])])
        return eval_run._answer_block(answer)

    return target


def score_run(run: Any, example: Any) -> dict[str, Any]:
    """Row evaluator: the four failure flags from the local scorer."""
    fixture_id = str(example.inputs["fixture_id"])
    return {"results": evaluator_feedback(fixture_id, run.outputs or {}, fixtures_path=FIXTURES)}


def score_experiment(runs: Sequence[Any], examples: Sequence[Any]) -> dict[str, Any]:
    """Summary evaluator: the pack's counts and worst errors, as ``run.py`` reports them."""
    answers = [
        {"fixture_id": example.inputs["fixture_id"], "outputs": run.outputs or {}}
        for run, example in zip(runs, examples, strict=True)
    ]
    scores = report_from_answers("langsmith", "summary", answers, fixtures_path=FIXTURES)["scores"]
    return {"results": [{"key": key, "score": scores[col]} for key, col in SUMMARY_KEYS.items()]}


def experiment_metadata(provider: str, track: str, *, dataset: str, commit: str) -> dict[str, Any]:
    """Return what an experiment must say about where its numbers came from."""
    fixtures = eval_run.load_fixtures()
    return {
        "calculator_version": fixtures[0].calculator_version,
        "provider": provider,
        "track": track,
        "commit_sha": commit,
        "dataset": dataset,
        "fixtures": len(fixtures),
    }


def _answer_row(row: Mapping[str, Any]) -> dict[str, Any]:
    example = row["example"]
    results = row["evaluation_results"]["results"]
    return {
        "fixture_id": str(example.inputs["fixture_id"]),
        "outputs": row["run"].outputs or {},
        "feedback": {result.key: result.score for result in results},
        "reference": example.outputs,
    }


def _sdk_evaluate() -> Callable[..., Any]:
    try:
        from langsmith import evaluate
    except ImportError as exc:
        raise SystemExit("the LangSmith SDK is not installed: pip install langsmith") from exc
    return evaluate


def run_experiment(
    provider: str,
    track: str,
    *,
    client: Any,
    commit: str,
    evaluate_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Run the experiment, then score every row locally and return those scores."""
    dataset = dataset_name(FIXTURES)
    evaluate = evaluate_fn or _sdk_evaluate()
    results = evaluate(
        build_target(provider, track),
        data=dataset,
        evaluators=[score_run],
        summary_evaluators=[score_experiment],
        experiment_prefix=f"{provider}.{track}",
        metadata=experiment_metadata(provider, track, dataset=dataset, commit=commit),
        client=client,
    )
    answers = [_answer_row(row) for row in results]
    report = report_from_answers(provider, track, answers, fixtures_path=FIXTURES)
    return {
        "experiment_name": results.experiment_name,
        "url": getattr(results, "url", None),
        "dataset": dataset,
        "scores": report["scores"],
    }


def mismatches(seen: Mapping[str, Any], expected: Mapping[str, Any]) -> list[str]:
    """Name every compared column where LangSmith and the local result differ."""
    return [
        f"{column}: langsmith {seen[column]} != local {expected[column]}"
        for column in COMPARED
        if seen[column] != expected[column]
    ]


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--track", required=True, choices=eval_run.TRACKS)
    parser.add_argument(
        "--commit",
        default=os.environ.get("GITHUB_SHA", ""),
        help="commit SHA recorded on the experiment (default: $GITHUB_SHA)",
    )
    parser.add_argument("--expect", type=Path, help="results JSON the scores must equal")
    parsed = parser.parse_args(argv)
    if not parsed.commit:
        parser.error('--commit is required, e.g. --commit "$(git rev-parse HEAD)"')
    return parsed


def main(argv: Sequence[str] | None = None) -> int:
    """Run one experiment, print its name, URL and scores, and check --expect."""
    parsed = _arguments(argv)
    outcome = run_experiment(
        parsed.provider, parsed.track, client=client_from_env(), commit=parsed.commit
    )
    print(json.dumps(outcome, indent=2))  # noqa: T201
    if parsed.expect is None:
        return 0
    expected = json.loads(parsed.expect.read_text(encoding="utf-8"))["scores"]
    differ = mismatches(outcome["scores"], expected)
    if differ:
        raise SystemExit("scores differ from " + str(parsed.expect) + ": " + "; ".join(differ))
    print(f"scores match {parsed.expect}")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
