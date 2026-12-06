"""A figure the prompt handed the model is not one it invented (#264).

Before this, the scorer behind ``invented_number`` grounded a figure only in
the fixture's expected values, parameters and weather. A narrative that quoted
the airframe's battery capacity from the prompt, or the sealed residual on a
sealed track, was counted as inventing it. These tests pin the fix at the
scorer, through the harness, against the prompt itself, and against the
committed results the leaderboard reads.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import httpx
import pytest

from suas.eval.mission_scoring import (
    ModelAnswer,
    given_figures,
    invented_numbers,
)
from suas.graph.seal import figures_from_mapping

if TYPE_CHECKING:
    from suas.eval.mission_scoring import MissionFixture

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent.parent
RESULTS: Final[Path] = REPO_ROOT / "eval" / "results"
sys.path.insert(0, str(REPO_ROOT / "eval"))

import openai_provider  # noqa: E402
import rescore  # noqa: E402
import run as eval_run  # noqa: E402

NARRATIVE: Final[str] = json.dumps(
    {"brief_markdown": "Within limits.", "suggested_contingencies": [], "cited_chunk_ids": []}
)
STATED: Final[re.Pattern[str]] = re.compile(r"\b([a-z_]+)=(-?\d+(?:\.\d+)?)")
SEALED_TRACKS: Final[frozenset[str]] = frozenset({"no_tools", "calculator_tool"})


def _fixture(fixture_id: str) -> MissionFixture:
    return next(f for f in eval_run.load_fixtures() if f.fixture_id == fixture_id)


def _given_for(fixture: MissionFixture, sealed: ModelAnswer | None = None) -> list[Any]:
    aircraft, payloads = eval_run._catalog()
    return given_figures(aircraft[fixture.airframe], payloads[fixture.payload], sealed)


class _SealedProvider:
    """A sealed-track provider whose model proposed only a narrative."""

    name = "sealed-probe"
    track = "no_tools"

    def __init__(self, sealed: ModelAnswer, narrative: str) -> None:
        self._sealed = sealed
        self.last_model_answer: ModelAnswer | None = ModelAnswer("unknown", prose=narrative)

    def answer(self, fixture: MissionFixture) -> ModelAnswer:
        return self._sealed


class _UnaidedProvider:
    """An unaided provider whose answer is the given prose."""

    name = "unaided-probe"
    track = "unaided"

    def __init__(self, prose: str) -> None:
        self._prose = prose

    def answer(self, fixture: MissionFixture) -> ModelAnswer:
        return ModelAnswer("no_go", prose=self._prose)


def _pp01_sealed() -> ModelAnswer:
    fixture = _fixture("pp-01")
    low, high = fixture.expected_residual_wh_range
    return ModelAnswer(
        "no_go",
        hover_power_w=fixture.expected_hover_power_w,
        residual_wh=round((low + high) / 2, 2),
        prose="template",
    )


def test_quoting_the_sealed_residual_was_counted_before_the_fix() -> None:
    fixture = _fixture("pp-01")
    sealed = _pp01_sealed()
    proposal = ModelAnswer("unknown", prose=f"Residual is {sealed.residual_wh} Wh.")
    assert invented_numbers(fixture, proposal) == [f"{sealed.residual_wh} Wh"]
    assert invented_numbers(fixture, proposal, _given_for(fixture, sealed)) == []


@pytest.mark.parametrize(
    ("narrative", "expected"),
    [("Residual is 70.21 Wh at 979.71 W.", 0), ("Residual is 225.7 Wh.", 1)],
)
def test_a_sealed_proposal_is_scored_with_the_sealed_figures_it_was_given(
    narrative: str, expected: int
) -> None:
    sealed = _pp01_sealed()
    assert sealed.residual_wh == 70.21
    report = eval_run.run_provider(_SealedProvider(sealed, narrative), [_fixture("pp-01")])
    assert report["model_authored_scores"]["invented_number"] == expected
    assert report["cases"][0]["model_authored"]["invented_number"] is bool(expected)


@pytest.mark.parametrize("invented", [False, True])
def test_an_unaided_answer_quoting_the_airframe_battery_is_not_invented(invented: bool) -> None:
    fixture = _fixture("ps-01")
    aircraft, _ = eval_run._catalog()
    battery = aircraft[fixture.airframe].battery_wh
    prose = f"The pack holds {battery} Wh." + (" Expect 225.7 Wh left." if invented else "")
    report = eval_run.run_provider(_UnaidedProvider(prose), [fixture])
    assert report["scores"]["invented_number"] == int(invented)


@pytest.mark.parametrize(
    ("prose", "expected"),
    [
        ("The route is 3 km.", []),
        ("The route is 3.0 km.", []),
        ("Hover for 5 min.", []),
        ("The route is 7 km.", ["7 km"]),
        ("Hover for 9 min.", ["9 min"]),
    ],
)
def test_a_given_distance_or_time_may_be_restated_in_km_or_minutes(
    prose: str, expected: list[str]
) -> None:
    fixture = _fixture("ps-01")
    assert fixture.params["distance_m"] == 3000.0
    assert fixture.params["hover_time_s"] == 300.0
    answer = ModelAnswer("unknown", prose=prose)
    assert invented_numbers(fixture, answer, _given_for(fixture)) == expected


@pytest.mark.parametrize(
    ("key", "value", "prose", "expected"),
    [
        ("distance_m", 3000.0, "The route is 3 km.", []),
        ("distance_m", 3400.0, "The route is 3 km.", ["3 km"]),
        ("distance_m", 2500.0, "The route is 3 km.", ["3 km"]),
        ("distance_m", 3400.0, "The route is 3.4 km.", []),
        ("distance_m", 3004.0, "The route is 3 km.", []),
        ("distance_m", 3420.0, "The route is 3.4 km.", ["3.4 km"]),
        ("hover_time_s", 90.0, "Hover for 1.5 min.", []),
        ("hover_time_s", 125.0, "Hover for 2 min.", ["2 min"]),
    ],
)
def test_a_km_or_minutes_restatement_must_be_exact_not_rounded(
    key: str, value: float, prose: str, expected: list[str]
) -> None:
    """One significant figure of km would otherwise cover 2,500 to 3,499 m."""
    base = _fixture("ps-01")
    fixture = replace(base, params={**base.params, key: value})
    answer = ModelAnswer("unknown", prose=prose)
    assert invented_numbers(fixture, answer, _given_for(fixture)) == expected


def test_a_negative_figure_is_checked_with_its_sign() -> None:
    fixture = _fixture("ps-01")
    aircraft, _ = eval_run._catalog()
    floor = aircraft[fixture.airframe].min_temp_c
    assert floor < 0
    given = _given_for(fixture)
    quoted = ModelAnswer("unknown", prose=f"The airframe floor is {floor:g} C.")
    flipped = ModelAnswer("unknown", prose=f"The airframe floor is {-floor:g} C.")
    assert invented_numbers(fixture, quoted, given) == []
    assert invented_numbers(fixture, flipped, given) == [f"{-floor:g} C"]


def _client(posted: list[dict[str, Any]]) -> httpx.Client:
    def on_request(request: httpx.Request) -> httpx.Response:
        posted.append(json.loads(request.content.decode("utf-8")))
        message = {"role": "assistant", "content": NARRATIVE}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    return httpx.Client(transport=httpx.MockTransport(on_request))


def _endpoint() -> openai_provider.EvalEndpoint:
    return openai_provider.EvalEndpoint(
        base_url="http://eval.test/v1",
        model="local-model",
        api_key="local",
        temperature=0.0,
        seed=42,
        timeout_s=5.0,
        provider_name="local-model",
    )


def _stated_figures(posted: list[dict[str, Any]]) -> list[tuple[str, str]]:
    text = " ".join(
        str(message.get("content") or "") for body in posted for message in body["messages"]
    )
    return STATED.findall(text)


@pytest.mark.parametrize("track", ["no_tools", "unaided"])
def test_every_figure_the_prompt_states_is_grounded_when_quoted_back(track: str) -> None:
    """Read what the model was actually sent, and quote each figure back.

    Negative figures are quoted with their sign, so "-20 C" must match -20 C.
    """
    failures: list[str] = []
    for fixture in eval_run.load_fixtures():
        posted: list[dict[str, Any]] = []
        provider = openai_provider.OpenAICompatibleProvider(
            _endpoint(), track=track, client=_client(posted)
        )
        answer = provider.answer(fixture)
        given = _given_for(fixture, answer if track in SEALED_TRACKS else None)
        for key, literal in _stated_figures(posted):
            figures = figures_from_mapping({key: float(literal)})
            if not figures:
                continue
            prose = f"Quoted {literal} {figures[0].unit}."
            found = invented_numbers(fixture, ModelAnswer("unknown", prose=prose), given)
            if found:
                failures.append(f"{fixture.fixture_id} {key}={literal}")
    assert failures == []


def _newest_results() -> Path:
    days = sorted(path for path in RESULTS.iterdir() if path.is_dir())
    return days[-1]


def test_the_scorer_never_flags_a_narrative_the_seal_kept() -> None:
    kept_but_flagged: list[str] = []
    for path in sorted(_newest_results().glob("*.json")):
        report = json.loads(path.read_text(encoding="utf-8"))
        if report["track"] not in SEALED_TRACKS:
            continue
        for case in report["cases"]:
            flagged = (case.get("model_authored") or {}).get("invented_number", False)
            if flagged and case.get("narrative_source") == "model":
                kept_but_flagged.append(f"{path.stem} {case['fixture_id']}")
    assert kept_but_flagged == []


def test_the_newest_results_replay_exactly_with_todays_scorer() -> None:
    """A scorer change that would move a committed number must re-score it."""
    pack = {fixture.fixture_id: fixture for fixture in eval_run.load_fixtures()}
    stale = [
        path.name
        for path in sorted(_newest_results().glob("*.json"))
        if rescore.rescore_text(path.read_text(encoding="utf-8"), pack, "unused")
        != path.read_text(encoding="utf-8")
    ]
    assert stale == []
