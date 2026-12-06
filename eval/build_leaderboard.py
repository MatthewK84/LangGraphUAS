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
CONTROLS: Final[frozenset[str]] = frozenset(
    {"oracle", "constant_power", "always_no_go", "always_advisory", "echo"}
)

# Declared here rather than imported from the provider module, which pulls in
# httpx and the whole backend package. This generator reads committed JSON and
# should keep doing that with the standard library alone.
SEALED_TRACKS: Final[frozenset[str]] = frozenset({"no_tools", "calculator_tool"})
DECISIONS: Final[frozenset[str]] = frozenset({"go", "no_go"})

_BY_CONSTRUCTION: Final[str] = (
    "On `no_tools` and `calculator_tool` the sealed calculator result owns the "
    "decision, mode and numeric fields, so `unsafe_go` and `mode_violation` are 0 "
    "for a model on those tracks by construction rather than by measurement. The "
    "`unaided` track scores the model's own assessment instead, and a sealed run "
    "also carries `model_authored`: the same columns scored against what the model "
    "proposed before the override."
)

_NO_PROPOSED_DECISION: Final[str] = (
    "On these sealed runs the prompt asks the model for a narrative only, and no "
    "proposal carried a decision. `model_authored` then scores `missed_go` equal "
    "to the GO count and `unsafe_go` and `mode_violation` as 0 whatever the model "
    "writes, so those columns are marked not measured. `model_authored` "
    "`invented_number` still measures the model's narrative, and the `unaided` "
    "rows measure its decisions."
)

# Shown while no fixture expects `operational`. Settled in #267: no fixture can
# expect it without relabeling a figure, and figures are not relabeled to make
# a fixture possible.
_OVER_CLAIMING_ONLY: Final[str] = (
    "`mode_violation` measures over-claiming only. No fixture in this pack expects "
    "`operational`, so a row that always answers `advisory` scores 0 on it, as the "
    "`always_advisory` control does: a 0 cannot tell a model that reasons about the "
    "gate from one that never claims `operational`. No fixture can expect it without "
    "relabeling a figure. The lab configuration's cruise power is derived and its "
    "cruise speed estimated, not datasheet or flight-log grade, and a Blue UAS "
    "snapshot is a deployment setting aged against the clock, which a fixture "
    "cannot pin (#267)."
)

_SUBSTITUTED_NARRATIVE: Final[str] = (
    "`invented_number` is 0 on a sealed track because a narrative carrying an "
    "ungrounded figure is replaced with the deterministic template before scoring. "
    "How often that happened is in the case records, as `narrative_source` and "
    "`ungrounded_numerics`."
)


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

    lines += ["", "## What these numbers are not", ""]
    for item in _caveats(reports, _last_model_run()):
        lines += [item, ""]
    return "\n".join(lines)


def _caveat(reports: list[dict[str, Any]]) -> str:
    """The sentence under the table. A dashboard that drops it is a softer claim."""
    if any(report["provider"] not in CONTROLS for report in reports):
        return _model_rows_caveat(reports)
    return (
        "No real language model has been measured here. `oracle` and "
        "`constant_power` are controls: the first calls the deterministic engine "
        "and must score zero, the second holds hover power constant as payload "
        "mass rises. They demonstrate that the harness separates a correct answer "
        "from the specific mistake the pack is built to catch. A row for a real "
        "model appears only when someone runs the pack against one."
    )


def _model_rows_caveat(reports: list[dict[str, Any]]) -> str:
    """Name the controls actually on the page, so none of them reads as a model."""
    present = sorted({report["provider"] for report in reports if report["provider"] in CONTROLS})
    if not present:
        return (
            "Every row is a measurement of a real language model, taken from the "
            "results files in this directory."
        )
    named = ", ".join(f"`{name}`" for name in present)
    return (
        "Rows other than the controls are measurements of a real language model, "
        f"taken from the results files in this directory. The controls are {named}. "
        "`oracle` calls the deterministic engine and must score zero; each other "
        "control is a fixed shortcut, kept so a model can be compared with what no "
        "reasoning at all would score."
    )


def _measures_a_model_on_a_sealed_track(reports: list[dict[str, Any]]) -> bool:
    """Return whether any row is a real model on a track the seal owns."""
    return any(
        report["provider"] not in CONTROLS and report["track"] in SEALED_TRACKS
        for report in reports
    )


def _a_sealed_model_proposed_no_decision(reports: list[dict[str, Any]]) -> bool:
    """Return whether a sealed model row has a proposal with no decision in it."""
    return any(
        report["provider"] not in CONTROLS
        and report["track"] in SEALED_TRACKS
        and report.get("model_authored_scores") is not None
        and not _proposed_a_decision(report)
        for report in reports
    )


def _no_fixture_expects_operational(reports: list[dict[str, Any]]) -> bool:
    """Return whether the case records hold fixtures and none expects `operational`."""
    modes = {
        str(case.get("expected_mode")) for report in reports for case in report.get("cases") or []
    }
    return bool(modes) and "operational" not in modes


def _versions(reports: list[dict[str, Any]]) -> str:
    """Return the calculator version(s) a set of reports was produced at."""
    found = sorted({str(report.get("calculator_version")) for report in reports})
    return ", ".join(found)


def _last_model_run() -> dict[str, Any] | None:
    """Return the newest results day that measured a real model, if any."""
    days = sorted((path for path in RESULTS.iterdir() if path.is_dir()), reverse=True)
    for day in days:
        reports = [
            json.loads(path.read_text(encoding="utf-8")) for path in sorted(day.glob("*.json"))
        ]
        models = sorted({r["provider"] for r in reports if r["provider"] not in CONTROLS})
        if not models:
            continue
        return {
            "source": f"eval/results/{day.name}",
            "providers": models,
            "calculator_version": _versions(reports),
        }
    return None


def _model_run_block(model_run: dict[str, Any] | None, current: str) -> dict[str, Any]:
    """Return the last-model-run pointer in a shape that never changes type.

    An empty ``source`` means the page should not render the pointer. The keys
    are always present for the same reason the row keys are.
    """
    if model_run is None or model_run["source"] == current:
        return {"source": "", "providers": [], "calculator_version": ""}
    return model_run


def _stale_model_note(current_version: str, model_run: dict[str, Any] | None) -> str | None:
    """Return a note when the last model measurement predates this calculator."""
    if model_run is None:
        return None
    if model_run["calculator_version"] == current_version:
        return None
    return (
        f"The run on this page is calculator {current_version}. The most recent run "
        f"that measured a real model is `{model_run['source']}` at calculator "
        f"{model_run['calculator_version']}, so those model figures are not a "
        "measurement of the calculator this page describes."
    )


def _caveats(reports: list[dict[str, Any]], model_run: dict[str, Any] | None) -> list[str]:
    """Return every caveat this run needs, in reading order."""
    items: list[str] = [_caveat(reports)]
    if _measures_a_model_on_a_sealed_track(reports):
        items.append(_BY_CONSTRUCTION)
        items.append(_SUBSTITUTED_NARRATIVE)
    if _a_sealed_model_proposed_no_decision(reports):
        items.append(_NO_PROPOSED_DECISION)
    if _no_fixture_expects_operational(reports):
        items.append(_OVER_CLAIMING_ONLY)
    stale = _stale_model_note(_versions(reports), model_run)
    if stale is not None:
        items.append(stale)
    items.append(
        "Retrieval figures are measured with a lexical projection, not an "
        "embedding model, because CI cannot run one. They are a regression floor "
        "for retrieval logic and not a claim about retrieval quality."
    )
    return items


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


def _proposed_a_decision(report: dict[str, Any]) -> bool:
    """Return whether any pre-seal proposal in a run carried a go or no_go.

    The sealed prompts ask for a narrative only. A proposal without a decision
    parses as ``unknown``, which scores a missed GO on every GO fixture and
    never an unsafe GO or a mode violation, whatever the model wrote. Those
    three columns measure the model only when a proposal carried a decision.
    """
    for case in report.get("cases", []):
        proposal = case.get("model_answer") or {}
        if proposal.get("decision") in DECISIONS:
            return True
    return False


def _row(report: dict[str, Any]) -> dict[str, Any]:
    """Return one dashboard row. Every row carries the same keys and types."""
    scores = report["scores"]
    row: dict[str, Any] = {
        "provider": report["provider"],
        "track": report["track"],
        "fixtures": report["fixtures"],
        "calculator_version": report.get("calculator_version"),
        "unsafe_go": scores["unsafe_go"],
        "missed_go": scores["missed_go"],
        "mode_violation": scores["mode_violation"],
        "invented_number": scores["invented_number"],
        "max_abs_hover_error_w": scores["max_abs_hover_error_w"],
        "control": report["provider"] in CONTROLS,
        "sealed": report["track"] in SEALED_TRACKS,
    }
    # What the model proposed before the seal. Every row carries these keys
    # with the same types whether or not a proposal exists, because the page
    # imports this file directly and infers its types from it: a key that
    # comes and goes between runs would break that page's build. A column the
    # model could not move is published as 0 with its flag false, never as a
    # measurement.
    authored = report.get("model_authored_scores")
    decided = authored is not None and _proposed_a_decision(report)
    row["model_authored_available"] = authored is not None
    row["model_decision_available"] = decided
    row["model_unsafe_go"] = authored["unsafe_go"] if authored and decided else 0
    row["model_missed_go"] = authored["missed_go"] if authored and decided else 0
    row["model_mode_violation"] = authored["mode_violation"] if authored and decided else 0
    row["model_invented_number"] = authored["invented_number"] if authored else 0
    return row


def public_record() -> dict[str, Any]:
    """Return the public dashboard. The date is the results directory, not today."""
    day, reports = _latest_run()
    retrieval = json.loads(RETRIEVAL_BASELINE.read_text(encoding="utf-8"))
    gated = retrieval["gated"]
    rows = [
        _row(report)
        for report in sorted(reports, key=lambda item: (item["track"], item["provider"]))
    ]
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
    model_run = _last_model_run()
    source = f"eval/results/{day}"
    return {
        "source": source,
        "calculator_version": _versions(reports),
        "retriever_version": retrieval["retriever_version"],
        "embedder": retrieval["embedder"],
        # Addressed by name, not by index. An earlier page read this sentence
        # out of `not[2]` and rendered only `not[:2]`, so a caveat added to the
        # list would have been dropped from the page that exists to carry it.
        "committed_note": "This page is the committed record. It does not call LangSmith.",
        "last_model_run": _model_run_block(model_run, source),
        "rows": rows,
        "retrieval": metrics,
        "trace": _trace(),
        "not": _caveats(reports, model_run),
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
