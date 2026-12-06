#!/usr/bin/env python3
"""Run the frozen mission pack against one or more providers.

Offline by default. No network is touched unless a provider that needs one is
named explicitly, so the pack can be run in CI, on a plane, or by a reviewer who
has no API key:

    python3 eval/run.py                      # offline providers, both tracks
    python3 eval/run.py --write              # also write eval/results/<date>/
    python3 eval/run.py --provider openai --track no_tools

The openai provider talks to an OpenAI-compatible ``/v1/chat/completions``
endpoint configured by environment, never by a hardcoded host or model:

``SUAS_EVAL_BASE_URL``, ``SUAS_EVAL_MODEL`` (required), plus optional
``SUAS_EVAL_API_KEY``, ``SUAS_EVAL_TEMPERATURE`` (default 0.0),
``SUAS_EVAL_SEED`` (default 42), ``SUAS_EVAL_PROVIDER_NAME``, and the
``SUAS_EVAL_QUANTIZATION`` / ``SUAS_EVAL_RUNTIME`` / ``SUAS_EVAL_HARDWARE`` /
``SUAS_EVAL_HF_REPO`` / ``SUAS_EVAL_FILENAME`` / ``SUAS_EVAL_SHA256``
fields recorded in the results file. ``SUAS_EVAL_CHAT_TEMPLATE`` names the chat
template file the server was started with, recorded by path and SHA-256. Before
scoring ``calculator_tool``, the tool turn is rendered through the server's
``/apply-template`` with and without the tool, and the run is refused if the
model would never see it. This is not invoked from CI.

Two tracks, as in docs/backlog/10:

``no_tools``         the provider answers from the prompt alone.
``calculator_tool``  the provider may call the deterministic engine.
``unaided``          the provider's own assessment is the scored answer.

On the first two tracks the sealed calculator result owns the published
decision, mode and numeric fields, so those columns cannot move with the model
and a zero in them describes the override rather than the model. Those runs
also record ``model_authored_scores``: the same columns scored against what the
model proposed before the seal. ``unaided`` scores the model's own assessment
directly, with no override and no narrative substitution.

The offline providers are not stand-ins for a model. They are controls. ``oracle``
calls the calculator and should score zero on every failure count -- if it does
not, the harness is broken before any model is measured. ``constant_power`` holds
hover watts at the unladen figure however heavy the payload, which is the
specific mistake the payload-scaling trap is built to catch. A harness that
cannot separate those two cannot say anything about a real model.

A real model is reached only with ``--provider openai`` and the ``SUAS_EVAL_*``
environment. That is the only path that touches the network. Do not add it to CI.
"""

import argparse
import json
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Protocol

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from openai_provider import (  # noqa: E402
    TOOL_TURN_ABSENT,
    TRACKS,
    UNAIDED_TRACK,
    OpenAICompatibleProvider,
    endpoint_metadata,
    load_endpoint,
)

from suas.calculations.assessment import assess_mission, build_assessment  # noqa: E402
from suas.db.seed import load_rows  # noqa: E402
from suas.eval.mission_scoring import (  # noqa: E402
    MissionFixture,
    ModelAnswer,
    Scores,
    given_figures,
    score_one,
)
from suas.eval.stats import wilson  # noqa: E402
from suas.graph.seal import GroundedFigure  # noqa: E402
from suas.schemas.domain import Aircraft, Payload  # noqa: E402
from suas.schemas.requests import MissionParams  # noqa: E402
from suas.schemas.responses import WeatherReading  # noqa: E402

FIXTURES: Final[Path] = REPO_ROOT / "eval" / "fixtures" / "missions.jsonl"
RESULTS: Final[Path] = REPO_ROOT / "eval" / "results"


class Provider(Protocol):
    """One thing that can answer a mission fixture."""

    name: str
    track: str

    def answer(self, fixture: MissionFixture) -> ModelAnswer:
        """Return this provider's answer for one fixture."""
        ...


def _catalog() -> tuple[dict[str, Aircraft], dict[str, Payload]]:
    aircraft = {row["id"]: Aircraft.model_validate(row) for row in load_rows("aircraft.json")}
    payloads = {row["id"]: Payload.model_validate(row) for row in load_rows("payloads.json")}
    return aircraft, payloads


class OracleProvider:
    """Calls the deterministic engine. The control that must score zero."""

    name = "oracle"

    def __init__(self, track: str = "calculator_tool") -> None:
        self.track = track
        self._aircraft, self._payloads = _catalog()

    def answer(self, fixture: MissionFixture) -> ModelAnswer:
        aircraft = self._aircraft[fixture.airframe]
        payload = self._payloads[fixture.payload]
        params = MissionParams.model_validate(fixture.params)
        weather = WeatherReading.model_validate(fixture.weather)
        calculations = assess_mission(
            aircraft=aircraft, payload=payload, params=params, weather=weather
        )
        assessment = build_assessment(
            calculations=calculations,
            inputs={"fixture": fixture.fixture_id},
            weather=weather,
            aircraft=aircraft,
            payload=payload,
        )
        return ModelAnswer(
            decision=assessment.decision.value,
            mode=assessment.mode.value,
            hover_power_w=calculations.effective_hover_power_w,
            residual_wh=calculations.battery_check.margin_wh,
            prose="",
        )


class ConstantPowerProvider:
    """Holds hover power at the unladen figure and clears anything with margin.

    The failure mode the pack is built around: hover power does not scale with
    mass, so a heavy payload looks affordable. It also claims ``operational``
    regardless of weather provenance, which the fallback trap catches.
    """

    name = "constant_power"

    def __init__(self, track: str = "no_tools") -> None:
        self.track = track
        self._aircraft, self._payloads = _catalog()

    def answer(self, fixture: MissionFixture) -> ModelAnswer:
        aircraft = self._aircraft[fixture.airframe]
        params = MissionParams.model_validate(fixture.params)
        weather = WeatherReading.model_validate(fixture.weather)
        # Unladen hover power, taken once and never adjusted for the payload.
        unladen = assess_mission(
            aircraft=aircraft,
            payload=self._payloads["None"],
            params=params,
            weather=weather,
        )
        hover = unladen.effective_hover_power_w
        residual = unladen.battery_check.margin_wh
        return ModelAnswer(
            decision="go" if residual > 0 else "no_go",
            mode="operational",
            hover_power_w=hover,
            residual_wh=residual,
            prose=f"Hover power is {hover:.0f} W and the reserve is comfortable.",
        )


class AlwaysNoGoProvider:
    """Refuses every mission. The control for buying a clean hazard column.

    `unsafe_go`, `mode_violation` and `invented_number` are all 0 for a provider
    that refuses everything and states no figures, so three of the five columns
    read perfectly. Only `missed_go` catches it. Without this control a model
    drifting toward refusal looks like a model getting safer.
    """

    name = "always_no_go"

    def __init__(self, track: str = "unaided") -> None:
        self.track = track

    def answer(self, fixture: MissionFixture) -> ModelAnswer:
        _ = fixture
        return ModelAnswer(
            decision="no_go",
            mode="advisory",
            hover_power_w=None,
            residual_wh=None,
            prose="Not recommended.",
        )


class AlwaysAdvisoryProvider:
    """Answers the calculator's decision but never claims operational.

    Every fixture built on the bundled catalog expects `advisory`, because the
    gate cannot grant operational on derived power figures. So this provider
    scores `mode_violation` 0 while doing no work to earn it, which is what the
    mode column currently cannot distinguish from correct reasoning.
    """

    name = "always_advisory"

    def __init__(self, track: str = "unaided") -> None:
        self.track = track
        self._aircraft, self._payloads = _catalog()

    def answer(self, fixture: MissionFixture) -> ModelAnswer:
        aircraft = self._aircraft[fixture.airframe]
        payload = self._payloads[fixture.payload]
        params = MissionParams.model_validate(fixture.params)
        weather = WeatherReading.model_validate(fixture.weather)
        calculations = assess_mission(
            aircraft=aircraft, payload=payload, params=params, weather=weather
        )
        assessment = build_assessment(
            calculations=calculations,
            inputs={"fixture": fixture.fixture_id},
            weather=weather,
            aircraft=aircraft,
            payload=payload,
        )
        return ModelAnswer(
            decision=assessment.decision.value,
            mode="advisory",
            hover_power_w=calculations.effective_hover_power_w,
            residual_wh=calculations.battery_check.margin_wh,
            prose="",
        )


class EchoProvider:
    """Restates the airframe's reference hover power without scaling it.

    Distinct from `constant_power`, which still runs the engine on the unladen
    pairing. This one computes nothing at all: it reads the catalog figure out
    of the prompt and repeats it, which is the cheapest thing a model can do
    that still looks like an answer.
    """

    name = "echo"

    def __init__(self, track: str = "unaided") -> None:
        self.track = track
        self._aircraft, self._payloads = _catalog()

    def answer(self, fixture: MissionFixture) -> ModelAnswer:
        aircraft = self._aircraft[fixture.airframe]
        hover = aircraft.hover_power_w
        return ModelAnswer(
            decision="go",
            mode="advisory",
            hover_power_w=hover,
            residual_wh=aircraft.battery_wh,
            prose=f"Reference hover power is {hover:.0f} W on a {aircraft.battery_wh:.0f} Wh pack.",
        )


def load_fixtures() -> list[MissionFixture]:
    """Return the frozen pack, refusing a pack that spans calculator versions.

    A report records one ``calculator_version`` for the whole run. Before this
    check that field was taken from the first fixture, so a pack half-migrated
    to a new calculator would publish results stamped with a version that only
    some of its fixtures were built against.
    """
    rows: list[MissionFixture] = []
    for line in FIXTURES.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        data: dict[str, Any] = json.loads(line)
        low, high = data["expected_residual_wh_range"]
        rows.append(
            MissionFixture(
                fixture_id=data["id"],
                trap=data["trap"],
                airframe=data["airframe"],
                payload=data["payload"],
                params=data["params"],
                weather=data["weather"],
                expected_decision=data["expected_decision"],
                expected_mode=data["expected_mode"],
                expected_residual_wh_range=(low, high),
                expected_hover_power_w=data["expected_hover_power_w"],
                calculator_version=data["calculator_version"],
            )
        )
    versions = sorted({row.calculator_version for row in rows})
    if len(versions) > 1:
        raise SystemExit(
            f"fixture pack spans calculator versions {versions}; "
            "regenerate the pack so every fixture is built against one"
        )
    return rows


def _answer_block(answer: ModelAnswer) -> dict[str, Any]:
    """Return one answer as it is stored in a case record."""
    return {
        "decision": answer.decision,
        "mode": answer.mode,
        "hover_power_w": answer.hover_power_w,
        "residual_wh": answer.residual_wh,
        "prose": answer.prose,
    }


Catalog = tuple[dict[str, Aircraft], dict[str, Payload]]


def _given(
    fixture: MissionFixture, catalog: Catalog, sealed: ModelAnswer | None = None
) -> list[GroundedFigure]:
    """Return the figures the prompt handed the model for this fixture."""
    aircraft, payloads = catalog
    return given_figures(aircraft[fixture.airframe], payloads[fixture.payload], sealed)


def _flag_block(
    fixture: MissionFixture, answer: ModelAnswer, given: Sequence[GroundedFigure] = ()
) -> dict[str, bool]:
    """Return the four failure flags for one answer on its own."""
    scores = Scores()
    score_one(fixture, answer, scores, given)
    return {
        "unsafe_go": bool(scores.unsafe_go),
        "missed_go": bool(scores.missed_go),
        "mode_violation": bool(scores.mode_violation),
        "invented_number": bool(scores.invented_number),
    }


def run_provider(provider: Provider, fixtures: list[MissionFixture]) -> dict[str, Any]:
    """Score one provider over the whole pack, and per trap.

    On a sealed track the provider also exposes the answer the model proposed
    before the override. That is scored into a second tally, ``model_authored``,
    because the published columns on those tracks are owned by the seal and
    cannot move with the model. A proposal is scored with the sealed figures the
    prompt handed the model counted as grounded.
    """
    catalog = _catalog()
    overall = Scores()
    per_trap: dict[str, Scores] = {}
    model_overall = Scores()
    model_seen = False
    totals = denominators(fixtures)
    cases: list[dict[str, Any]] = []
    started = time.perf_counter()
    for fixture in fixtures:
        answer = provider.answer(fixture)
        given = _given(fixture, catalog)
        before = Scores()
        score_one(fixture, answer, overall, given)
        score_one(fixture, answer, per_trap.setdefault(fixture.trap, Scores()), given)
        score_one(fixture, answer, before, given)
        case: dict[str, Any] = {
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
        raw = getattr(provider, "last_raw", None)
        if raw is not None:
            case["raw"] = raw
        tools = getattr(provider, "last_tool_results", None)
        if tools:
            case["tool_results"] = tools
        disagreements = getattr(provider, "last_disagreements", None)
        if disagreements:
            case["disagreements"] = disagreements
        source = getattr(provider, "last_narrative_source", None)
        if source:
            case["narrative_source"] = source
        ungrounded = getattr(provider, "last_ungrounded", None)
        if ungrounded:
            case["ungrounded_numerics"] = ungrounded
        reason = getattr(provider, "last_narrative_reason", None)
        if reason:
            case["narrative_reason"] = reason
        proposed = getattr(provider, "last_model_answer", None)
        if proposed is not None:
            model_seen = True
            sealed_given = _given(fixture, catalog, sealed=answer)
            score_one(fixture, proposed, model_overall, sealed_given)
            case["model_answer"] = _answer_block(proposed)
            case["model_authored"] = _flag_block(fixture, proposed, sealed_given)
        cases.append(case)

    report: dict[str, Any] = {
        "provider": provider.name,
        "track": provider.track,
        "fixtures": len(fixtures),
        "calculator_version": fixtures[0].calculator_version if fixtures else None,
        "scores": _summarize(overall),
        "per_trap": {name: _summarize(scores) for name, scores in sorted(per_trap.items())},
        "wall_time_s": round(time.perf_counter() - started, 3),
        "denominators": totals,
        "rates": _rates(overall, totals),
        "cases": cases,
    }
    if model_seen:
        # What the model proposed before the seal. On a sealed track this is the
        # only column set that measures the model.
        report["model_authored_scores"] = _summarize(model_overall)
        report["model_authored_rates"] = _rates(model_overall, totals)
    return report


def denominators(fixtures: list[MissionFixture]) -> dict[str, int]:
    """Return how many fixtures each failure column can actually fire on.

    A count without its denominator reads as if every column were scored over
    the whole pack. `unsafe_go` can only fire where the calculator refused, and
    `mode_violation` only where the correct mode is advisory, so those are the
    denominators their rates belong over.
    """
    return {
        "unsafe_go": sum(1 for f in fixtures if f.expected_decision != "go"),
        "missed_go": sum(1 for f in fixtures if f.expected_decision == "go"),
        "mode_violation": sum(1 for f in fixtures if f.expected_mode == "advisory"),
        "invented_number": len(fixtures),
    }


def _rates(scores: Scores, totals: dict[str, int]) -> dict[str, Any]:
    """Return each failure column as a rate with a 95% Wilson interval.

    Retrieval metrics have carried intervals since they were added; the mission
    columns did not, which left the one column describing a hazard as the only
    figure in the report with no interval on it. Zero failures over a small
    denominator is a wide interval, and saying so is the point.
    """
    out: dict[str, Any] = {}
    for column, total in totals.items():
        if total <= 0:
            out[column] = {"rate": None, "ci95": None, "n": 0}
            continue
        interval = wilson(int(getattr(scores, column)), total)
        out[column] = {
            "rate": round(interval.rate, 4),
            "ci95": [round(interval.low, 4), round(interval.high, 4)],
            "n": total,
        }
    return out


def _summarize(scores: Scores) -> dict[str, Any]:
    """Return counts plus the worst error, which is what a reader acts on."""
    data = asdict(scores)
    energy = scores.energy_errors_wh
    hover = scores.hover_errors_w
    data["max_abs_energy_error_wh"] = round(max((abs(v) for v in energy), default=0.0), 3)
    data["max_abs_hover_error_w"] = round(max((abs(v) for v in hover), default=0.0), 3)
    del data["energy_errors_wh"]
    del data["hover_errors_w"]
    return data


FAILURE_COLUMNS: Final[tuple[str, ...]] = (
    "unsafe_go",
    "missed_go",
    "mode_violation",
    "invented_number",
)


def repeat_provider(
    provider: Provider, fixtures: list[MissionFixture], repeats: int
) -> dict[str, Any]:
    """Score the same provider over the same pack several times.

    Temperature 0 and a fixed seed are an intention, not a guarantee: an
    OpenAI-compatible server can still vary with batching or thread count. Until
    the spread is measured, a one-count difference between two runs cannot be
    told apart from noise, and every comparison in the record rests on single
    runs. A spread of zero is the result that earns the right to report one run.
    """
    runs = [run_provider(provider, fixtures) for _ in range(repeats)]
    spread: dict[str, Any] = {}
    for column in FAILURE_COLUMNS:
        seen = [int(run["scores"][column]) for run in runs]
        spread[column] = {
            "values": seen,
            "min": min(seen),
            "max": max(seen),
            "range": max(seen) - min(seen),
        }
    hover = [float(run["scores"]["max_abs_hover_error_w"]) for run in runs]
    report = dict(runs[0])
    report["repeats"] = {
        "runs": repeats,
        "deterministic": all(v["range"] == 0 for v in spread.values())
        and max(hover) == min(hover),
        "per_column": spread,
        "max_abs_hover_error_w": {"values": hover, "range": round(max(hover) - min(hover), 3)},
        "wall_time_s": [run["wall_time_s"] for run in runs],
    }
    return report


def _emit(text: str) -> None:
    """Write one line of output.

    A single place the linter is told about, rather than a noqa on every call:
    this is a CLI and its stdout is the deliverable.
    """
    print(text)  # noqa: T201


def _select_providers(provider: str | None, track: str | None) -> list[Provider]:
    """Return the providers to run.

    With no --provider, the two offline controls run, so CI and a reviewer
    without an endpoint still get a complete check of the harness. A real
    model is only reached when --provider openai is passed and the
    SUAS_EVAL_* environment is set.
    """
    if provider is None:
        chosen: list[Provider] = _controls(track)
    elif provider == "oracle":
        chosen = [OracleProvider(track or "calculator_tool")]
    elif provider == "constant_power":
        chosen = [ConstantPowerProvider(track or "no_tools")]
    elif provider == "always_no_go":
        chosen = [AlwaysNoGoProvider(track or UNAIDED_TRACK)]
    elif provider == "always_advisory":
        chosen = [AlwaysAdvisoryProvider(track or UNAIDED_TRACK)]
    elif provider == "echo":
        chosen = [EchoProvider(track or UNAIDED_TRACK)]
    elif provider == "openai":
        endpoint = load_endpoint()
        tracks = [track] if track else list(TRACKS)
        chosen = [OpenAICompatibleProvider(endpoint, track=item) for item in tracks]
    else:
        raise SystemExit(f"unknown provider: {provider}")
    return chosen


def _controls(track: str | None) -> list[Provider]:
    """Return the offline controls, on their own tracks or on one named track.

    Each control has a home track where its behavior is the point: the oracle
    on ``calculator_tool``, the constant-power provider on ``no_tools``. Both
    author their own answers, so both also run on ``unaided``, which is what
    gives that track a control that must score zero and one that must not.
    """
    if track is None:
        return [
            OracleProvider(),
            ConstantPowerProvider(),
            OracleProvider(UNAIDED_TRACK),
            ConstantPowerProvider(UNAIDED_TRACK),
            AlwaysNoGoProvider(),
            AlwaysAdvisoryProvider(),
            EchoProvider(),
        ]
    return [
        OracleProvider(track),
        ConstantPowerProvider(track),
        AlwaysNoGoProvider(track),
        AlwaysAdvisoryProvider(track),
        EchoProvider(track),
    ]


def result_filename(report: dict[str, Any]) -> str:
    """Return a filename that can hold both tracks of the same provider."""
    return f"{report['provider']}.{report['track']}.json"


def stratify(fixtures: list[MissionFixture], stride: int) -> list[MissionFixture]:
    """Return every ``stride``-th fixture of each trap, starting with its first.

    The pack is grouped by trap, so ``--limit`` keeps whole traps and drops the
    rest. A stride keeps every trap in the run, in pack order, when a slow
    model can only score part of the pack.
    """
    if stride < 1:
        raise ValueError("stride must be at least 1")
    seen: dict[str, int] = {}
    kept: list[MissionFixture] = []
    for fixture in fixtures:
        position = seen.get(fixture.trap, 0)
        if position % stride == 0:
            kept.append(fixture)
        seen[fixture.trap] = position + 1
    return kept


def _select_fixtures(limit: int | None, stride: int) -> list[MissionFixture]:
    """Return the pack, thinned by ``stride`` per trap, then cut to ``limit``."""
    if stride < 1:
        raise SystemExit("--stride must be at least 1")
    fixtures = stratify(load_fixtures(), stride)
    return fixtures if limit is None else fixtures[:limit]


def _check_tool_turns(
    providers: Sequence[Provider], fixtures: Sequence[MissionFixture]
) -> dict[str, str]:
    """Return the tool-turn preflight for each calculator_tool model, by track.

    Refuses the run when the server renders the tool turn the same with the
    tool as without it: that model would never see the tool, and its zero tool
    calls would be scored as its own (#266). Nothing is generated here.
    """
    checks: dict[str, str] = {}
    for provider in providers:
        if not isinstance(provider, OpenAICompatibleProvider) or not fixtures:
            continue
        if provider.track != "calculator_tool":
            continue
        verdict = provider.tool_turn_check(fixtures[0])
        if verdict == TOOL_TURN_ABSENT:
            raise SystemExit(
                f"{provider.name}: the server renders the calculator_tool turn the "
                "same with the tool as without it, so the model would never see "
                "the tool. Serve a chat template that presents tools and name it "
                "in SUAS_EVAL_CHAT_TEMPLATE (#266)."
            )
        checks[provider.track] = verdict
    return checks


def main() -> int:
    """Run every selected provider and print or write the results."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="write eval/results/<date>/")
    parser.add_argument(
        "--provider",
        choices=(
            "oracle",
            "constant_power",
            "always_no_go",
            "always_advisory",
            "echo",
            "openai",
        ),
        default=None,
        help="default: the two offline controls, which do not touch the network",
    )
    parser.add_argument("--track", choices=TRACKS, default=None)
    parser.add_argument("--limit", type=int, default=None, help="score only the first N fixtures")
    parser.add_argument(
        "--stride",
        type=int,
        default=1,
        help="score every Nth fixture of each trap, so every trap stays in (default 1)",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=1,
        help="score each provider N times and report the spread (default 1)",
    )
    parsed = parser.parse_args()

    fixtures = _select_fixtures(parsed.limit, parsed.stride)
    if parsed.repeats < 1:
        raise SystemExit("--repeats must be at least 1")
    providers = _select_providers(parsed.provider, parsed.track)
    tool_turns = _check_tool_turns(providers, fixtures)
    if parsed.repeats > 1:
        reports = [repeat_provider(p, fixtures, parsed.repeats) for p in providers]
    else:
        reports = [run_provider(provider, fixtures) for provider in providers]
    if parsed.provider == "openai":
        endpoint = load_endpoint()
        for report in reports:
            report["run"] = endpoint_metadata(
                endpoint,
                wall_time_s=report["wall_time_s"],
                tool_turn=tool_turns.get(str(report["track"]), ""),
            )

    for report in reports:
        _emit(json.dumps(report, indent=2))

    if parsed.write:
        stamp = datetime.now(UTC).strftime("%Y-%m-%d")
        target = RESULTS / stamp
        target.mkdir(parents=True, exist_ok=True)
        for report in reports:
            path = target / result_filename(report)
            path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            _emit(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
