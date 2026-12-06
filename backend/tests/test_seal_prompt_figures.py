"""The seal accepts a figure the prompt handed the model (#270).

A brief that quotes its own prompt back has invented nothing. Before this, the
eval seal grounded a narrative only in the sealed result, so quoting the
airframe, payload, mission inputs or weather from the eval prompt got the
template brief; and the live seal read the weather only as JSON text, which
has no unit beside its numbers, so a brief quoting the temperature or wind it
was given was replaced. These tests quote every figure each prompt states back
through its seal, check that an invented figure is still caught, and replay
today's seal over the committed results against the scorer.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import httpx
import pytest

from suas.graph.nodes import _vet_prose
from suas.graph.seal import (
    GroundedFigure,
    figures_from_mapping,
    figures_from_text,
    unsupported_numerics,
)
from suas.schemas.responses import WeatherReading
from suas.services.llm import _build_prompt

if TYPE_CHECKING:
    from suas.eval.mission_scoring import MissionFixture
    from suas.schemas.assessment import DeterministicAssessment
    from suas.schemas.responses import Calculations

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent.parent
RESULTS: Final[Path] = REPO_ROOT / "eval" / "results"
sys.path.insert(0, str(REPO_ROOT / "eval"))

import openai_provider  # noqa: E402
import run as eval_run  # noqa: E402

# The eval prompt states catalog figures as name=value and the mission inputs
# and weather as JSON; both forms are read.
STATED: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"\b([a-z_]+)=(-?\d+(?:\.\d+)?)"),
    re.compile(r'"([a-z_]+)":\s*(-?\d+(?:\.\d+)?)'),
)
SEALED_TRACKS: Final[frozenset[str]] = frozenset({"no_tools", "calculator_tool"})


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


def _assessor() -> openai_provider.OpenAICompatibleProvider:
    return openai_provider.OpenAICompatibleProvider(_endpoint(), track="no_tools")


def _quoted(text: str) -> list[str]:
    """Return every unit-bearing figure stated in a prompt, written as stated."""
    quoted: list[str] = []
    for pattern in STATED:
        for key, literal in pattern.findall(text):
            figures = figures_from_mapping({key: float(literal)})
            if figures:
                quoted.append(f"{literal} {figures[0].unit}")
    return quoted


def _brief(quoted: list[str]) -> str:
    return "Figures from the prompt: " + "; ".join(quoted) + "."


def _echo_client(sent: list[str]) -> httpx.Client:
    """A model that answers with a narrative quoting every figure it was sent."""

    def on_request(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        text = " ".join(str(message.get("content") or "") for message in body["messages"])
        quoted = _quoted(text)
        sent.extend(quoted)
        narrative = {
            "brief_markdown": _brief(quoted),
            "suggested_contingencies": [],
            "cited_chunk_ids": [],
        }
        message = {"role": "assistant", "content": json.dumps(narrative)}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    return httpx.Client(transport=httpx.MockTransport(on_request))


def test_an_eval_narrative_quoting_every_stated_figure_is_published() -> None:
    withheld: list[str] = []
    for fixture in eval_run.load_fixtures():
        sent: list[str] = []
        provider = openai_provider.OpenAICompatibleProvider(
            _endpoint(), track="no_tools", client=_echo_client(sent)
        )
        provider.answer(fixture)
        assert len(sent) >= 12, fixture.fixture_id
        if provider.last_narrative_source != "model":
            withheld.append(f"{fixture.fixture_id}: {provider.last_ungrounded}")
    assert withheld == []


def test_an_eval_narrative_with_an_invented_figure_still_gets_the_template() -> None:
    fixture = next(f for f in eval_run.load_fixtures() if f.fixture_id == "pp-01")
    narrative = json.dumps(
        {"brief_markdown": "Residual is 225.7 Wh.", "suggested_contingencies": []}
    )

    def on_request(request: httpx.Request) -> httpx.Response:
        message = {"role": "assistant", "content": narrative}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    client = httpx.Client(transport=httpx.MockTransport(on_request))
    provider = openai_provider.OpenAICompatibleProvider(
        _endpoint(), track="no_tools", client=client
    )
    answer = provider.answer(fixture)
    assert provider.last_narrative_source == "deterministic"
    assert provider.last_ungrounded == ["225.7 Wh"]
    assert "225.7" not in answer.prose


def _live_state(fixture: MissionFixture) -> tuple[dict[str, Any], str]:
    """Return a report-node state for one fixture and the live prompt it implies."""
    assessment, calculations = _assessor()._assess(fixture)
    weather = WeatherReading.model_validate(fixture.weather)
    state: dict[str, Any] = {
        "assessment": assessment.model_dump(mode="json"),
        "calculations": calculations.model_dump(),
        "weather": weather.model_dump(),
        "citations": [],
    }
    prompt = _build_prompt(
        is_viable=assessment.decision.value == "go",
        aircraft_name="probe",
        weather=weather,
        calculations=calculations,
    )
    return state, prompt


def test_a_live_brief_quoting_every_figure_in_its_prompt_is_published() -> None:
    withheld: list[str] = []
    for fixture in eval_run.load_fixtures():
        state, prompt = _live_state(fixture)
        stated = figures_from_text(prompt)
        assert {figure.unit for figure in stated} >= {"C", "m/s", "m", "Wh"}
        brief = _brief([f"{figure.value} {figure.unit}" for figure in stated])
        published, violations = _vet_prose(brief, state)
        if violations or published != brief:
            withheld.append(f"{fixture.fixture_id}: {violations}")
    assert withheld == []


def test_a_live_brief_with_an_invented_figure_is_still_replaced() -> None:
    fixture = next(f for f in eval_run.load_fixtures() if f.fixture_id == "ps-01")
    state, _ = _live_state(fixture)
    weather = WeatherReading.model_validate(fixture.weather)
    brief = f"Temperature {weather.temperature_c} C. Hover power is 90 W."
    published, violations = _vet_prose(brief, state)
    assert violations == ["unsupported_numeric:90 w"]
    assert published != brief


@pytest.mark.parametrize(
    ("prose", "figure", "expected"),
    [
        ("The route is 3 km.", GroundedFigure(3000.0, "m"), []),
        ("The route is 3 km.", GroundedFigure(3400.0, "m"), ["3 km"]),
        ("The route is 3.4 km.", GroundedFigure(3400.0, "m"), []),
        ("Hover for 1.5 min.", GroundedFigure(90.0, "s"), []),
        ("Hover for 2 min.", GroundedFigure(125.0, "s"), ["2 min"]),
        ("The route is 3 m.", GroundedFigure(3000.0, "km"), ["3 m"]),
    ],
)
def test_the_seal_accepts_an_exact_km_or_minutes_restatement_only(
    prose: str, figure: GroundedFigure, expected: list[str]
) -> None:
    assert unsupported_numerics(prose, "", figures=[figure]) == expected


def test_the_unit_blind_path_does_not_restate_units() -> None:
    assert unsupported_numerics("The route is 3 km.", "route 3000") == ["3 km"]


def _newest_results() -> Path:
    return sorted(path for path in RESULTS.iterdir() if path.is_dir())[-1]


def _seal_flags(
    prose: str,
    fixture: MissionFixture,
    catalog: eval_run.Catalog,
    sealed: tuple[DeterministicAssessment, Calculations],
) -> bool:
    aircraft, payloads = catalog
    stated = (aircraft[fixture.airframe], payloads[fixture.payload])
    return bool(openai_provider.ground_sealed_narrative(prose, fixture, stated, sealed)[1])


def test_todays_seal_and_the_scorer_agree_on_every_committed_proposal() -> None:
    """Replay each stored proposal through today's seal; the files keep run-time verdicts."""
    pack = {fixture.fixture_id: fixture for fixture in eval_run.load_fixtures()}
    catalog = eval_run._catalog()
    assessor = _assessor()
    disagree: list[str] = []
    replayed = 0
    for path in sorted(_newest_results().glob("*.json")):
        report = json.loads(path.read_text(encoding="utf-8"))
        if report["track"] not in SEALED_TRACKS:
            continue
        for case in report["cases"]:
            proposal = case.get("model_answer")
            if not proposal:
                continue
            fixture = pack[case["fixture_id"]]
            sealed = assessor._assess(fixture)
            replayed += 1
            seal_flags = _seal_flags(proposal["prose"], fixture, catalog, sealed)
            if seal_flags != case["model_authored"]["invented_number"]:
                disagree.append(f"{path.stem} {case['fixture_id']}")
    assert replayed > 0
    assert disagree == []
