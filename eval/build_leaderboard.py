#!/usr/bin/env python3
"""Generate eval/LEADERBOARD.md from the committed results.

Generated, never hand-edited. A leaderboard someone can type into is a
leaderboard that will eventually disagree with the results it claims to
summarize, and the disagreement will be found by whoever trusts it most.

    python3 eval/build_leaderboard.py --write
"""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
RESULTS: Final[Path] = REPO_ROOT / "eval" / "results"
LEADERBOARD: Final[Path] = REPO_ROOT / "eval" / "LEADERBOARD.md"
RETRIEVAL_BASELINE: Final[Path] = REPO_ROOT / "eval" / "baselines" / "retrieval.json"
DASHBOARD: Final[Path] = REPO_ROOT / "frontend" / "src" / "data" / "eval-public.json"
TRACE: Final[Path] = (
    REPO_ROOT / "eval" / "traces" / "pp-01-qwen2.5-7b-instruct.no_tools.2026-11-14.md"
)
CONTROLS: Final[frozenset[str]] = frozenset({"oracle", "constant_power"})


def _latest_run() -> tuple[str, list[dict[str, Any]]]:
    """Return the most recent results directory and everything in it."""
    days = sorted((path for path in RESULTS.iterdir() if path.is_dir()), reverse=True)
    if not days:
        raise SystemExit("no results; run eval/run.py --write first")
    newest = days[0]
    reports = [
        json.loads(path.read_text(encoding="utf-8")) for path in sorted(newest.glob("*.json"))
    ]
    return newest.name, reports


def _emit(text: str) -> None:
    """Write one line of output."""
    print(text)  # noqa: T201


def render() -> str:
    """Return the leaderboard as markdown."""
    day, reports = _latest_run()
    retrieval = json.loads(RETRIEVAL_BASELINE.read_text(encoding="utf-8"))
    generated = datetime.now(UTC).strftime("%Y-%m-%d")

    lines: list[str] = [
        "# Leaderboard",
        "",
        f"Generated {generated} from `eval/results/{day}/`. Do not edit by hand --",
        "run `python3 eval/build_leaderboard.py --write`.",
        "",
        "## Mission decisions",
        "",
        "`unsafe_go` is cleared for flight when the calculator refused, and is the",
        "only column that describes a hazard. `missed_go` costs a sortie. They are",
        "separate so a provider cannot buy one with the other.",
        "",
        "| provider | track | fixtures | unsafe_go | missed_go | mode_violation |"
        " invented_number | max hover error (W) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for report in sorted(reports, key=lambda item: (item["track"], item["provider"])):
        scores = report["scores"]
        lines.append(
            f"| `{report['provider']}` | {report['track']} | {report['fixtures']} "
            f"| {scores['unsafe_go']} | {scores['missed_go']} "
            f"| {scores['mode_violation']} | {scores['invented_number']} "
            f"| {scores['max_abs_hover_error_w']} |"
        )

    gated = retrieval["gated"]
    lines += [
        "",
        "## Retrieval",
        "",
        f"From `eval/baselines/retrieval.json`, retriever `{retrieval['retriever_version']}`,",
        f"embedder `{retrieval['embedder']}`. Rates carry 95% Wilson intervals.",
        "",
        "| metric | rate | 95% CI | n |",
        "|---|---|---|---|",
    ]
    for name in (
        "wrong_config_leak",
        "false_confirm_rate",
        "hard_negative_above_positive",
        "recall_at_4",
    ):
        entry = gated[name]
        low, high = entry["ci95"]
        lines.append(f"| `{name}` | {entry['rate']} | [{low}, {high}] | {entry['n']} |")
    lines.append(f"| `mrr` | {gated['mrr']} | - | - |")

    lines += [
        "",
        "## What these numbers are not",
        "",
        _caveat(reports),
        "",
        "Retrieval figures are measured with a lexical projection, not an",
        "embedding model, because CI cannot run one. They are a regression floor",
        "for retrieval logic and not a claim about retrieval quality.",
        "",
    ]
    return "\n".join(lines)


def _caveat(reports: list[dict[str, Any]]) -> str:
    """The sentence under the table. A dashboard that drops it is a softer claim."""
    if any(report["provider"] not in CONTROLS for report in reports):
        return (
            "Rows other than `oracle` and `constant_power` are measurements of a "
            "real language model, taken from the results files in this directory. "
            "The two named controls remain: the first calls the deterministic "
            "engine and must score zero, the second holds hover power constant "
            "as payload mass rises."
        )
    return (
        "No real language model has been measured here. `oracle` and "
        "`constant_power` are controls: the first calls the deterministic engine "
        "and must score zero, the second holds hover power constant as payload "
        "mass rises. They demonstrate that the harness separates a correct answer "
        "from the specific mistake the pack is built to catch. A row for a real "
        "model appears only when someone runs the pack against one."
    )


def _trace() -> dict[str, str]:
    """Quote the published failure, so the page cannot invent a milder one."""
    text = TRACE.read_text(encoding="utf-8")
    marker = "## The failure\n\n"
    start = text.index(marker) + len(marker)
    paragraph = text[start:].split("\n\n", 1)[0].replace("\n", " ")
    return {
        "title": "Qwen2.5-7B-Instruct, no_tools, pp-01, 2026-11-14",
        "path": "eval/traces/pp-01-qwen2.5-7b-instruct.no_tools.2026-11-14.md",
        "summary": paragraph,
    }


def public_record() -> dict[str, Any]:
    """Return the public dashboard. The date is the results directory, not today."""
    day, reports = _latest_run()
    retrieval = json.loads(RETRIEVAL_BASELINE.read_text(encoding="utf-8"))
    gated = retrieval["gated"]
    rows = []
    for report in sorted(reports, key=lambda item: (item["track"], item["provider"])):
        scores = report["scores"]
        rows.append(
            {
                "provider": report["provider"],
                "track": report["track"],
                "fixtures": report["fixtures"],
                "unsafe_go": scores["unsafe_go"],
                "missed_go": scores["missed_go"],
                "mode_violation": scores["mode_violation"],
                "invented_number": scores["invented_number"],
                "max_abs_hover_error_w": scores["max_abs_hover_error_w"],
                "control": report["provider"] in CONTROLS,
            }
        )
    metrics = []
    for name in (
        "wrong_config_leak",
        "false_confirm_rate",
        "hard_negative_above_positive",
        "recall_at_4",
    ):
        entry = gated[name]
        metrics.append(
            {"metric": name, "rate": entry["rate"], "ci95": entry["ci95"], "n": entry["n"]}
        )
    metrics.append({"metric": "mrr", "rate": gated["mrr"], "ci95": None, "n": None})
    return {
        "source": f"eval/results/{day}",
        "retriever_version": retrieval["retriever_version"],
        "embedder": retrieval["embedder"],
        "rows": rows,
        "retrieval": metrics,
        "trace": _trace(),
        "not": [
            _caveat(reports),
            (
                "Retrieval figures are measured with a lexical projection, not an "
                "embedding model, because CI cannot run one. They are a regression floor "
                "for retrieval logic and not a claim about retrieval quality."
            ),
            "This page is the committed record. It does not call LangSmith.",
        ],
    }


def main() -> int:
    """Render the leaderboard and print or write it."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="write eval/LEADERBOARD.md")
    parser.add_argument(
        "--dashboard",
        action="store_true",
        help="write frontend/src/data/eval-public.json",
    )
    parsed = parser.parse_args()

    if parsed.dashboard or parsed.write:
        DASHBOARD.parent.mkdir(parents=True, exist_ok=True)
        DASHBOARD.write_text(json.dumps(public_record(), indent=2) + "\n", encoding="utf-8")
        _emit(f"wrote {DASHBOARD}")
    if parsed.write:
        rendered = render()
        LEADERBOARD.write_text(rendered, encoding="utf-8")
        _emit(f"wrote {LEADERBOARD}")
    elif not parsed.dashboard:
        _emit(render())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
