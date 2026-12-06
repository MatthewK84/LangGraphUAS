"""A reply that does not parse as a brief is never published (#265).

The seal checks a narrative's figures and its go-language. A reply cut off at
the token cap is neither a brief nor a claim, so it passed both checks and was
published whole: en-03 on Qwen `no_tools` in `eval/results/2026-12-05/` is
truncated JSON, with `narrative_source` `model`. Now both paths publish the
template brief instead and say why: the eval case records
`narrative_reason: unparsed_reply`, and the live plan response gives the reason
and counts a seal violation. These tests use en-03's stored reply on both paths.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver

from suas.api.narrative import REASON_UNPARSED, narrative_reason
from suas.config import Settings
from suas.errors import ReplyNotParsedError
from suas.graph.dependencies import GraphDependencies
from suas.graph.seal import UNPARSED_REPLY, render_template_brief
from suas.graph.workflow import build_mission_graph
from suas.schemas.assessment import DeterministicAssessment
from suas.services.llm import ReportService, _narrative_from_response
from tests.conftest import CALM_WEATHER, FakeWeatherService

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent.parent
EN03_RESULTS: Final[Path] = (
    REPO_ROOT / "eval" / "results" / "2026-12-05" / "qwen2.5-7b-instruct.no_tools.json"
)
sys.path.insert(0, str(REPO_ROOT / "eval"))

import openai_provider  # noqa: E402
import rescore  # noqa: E402
import run as eval_run  # noqa: E402

GOOD_BRIEF: Final[str] = "Hold until the wind drops."
GOOD_REPLY: Final[str] = json.dumps(
    {"brief_markdown": GOOD_BRIEF, "suggested_contingencies": [], "cited_chunk_ids": []}
)
# Replies that carry no brief, besides en-03's: no brief text, blank brief
# text, a list over the schema's limit, and plain prose with no JSON at all.
NOT_A_BRIEF: Final[tuple[str, ...]] = (
    json.dumps({"suggested_contingencies": ["Land"], "cited_chunk_ids": []}),
    json.dumps({"brief_markdown": "   ", "suggested_contingencies": []}),
    json.dumps({"brief_markdown": GOOD_BRIEF, "cited_chunk_ids": [f"c-{n}" for n in range(13)]}),
    GOOD_BRIEF,
)
_BODY: Final[dict[str, Any]] = {
    "aircraft_id": "Skydio_X10D",
    "payload_id": "None",
    "mission_params": {
        "distance_m": 2000.0,
        "hover_time_s": 120.0,
        "target_altitude_m": 120.0,
        "elevation_m": 0.0,
        "latitude": 34.0,
        "longitude": -80.0,
    },
}


def _en03_reply() -> str:
    report = json.loads(EN03_RESULTS.read_text(encoding="utf-8"))
    case = next(item for item in report["cases"] if item["fixture_id"] == "en-03")
    return str(case["raw"])


def _fixture(fixture_id: str) -> Any:
    return next(item for item in eval_run.load_fixtures() if item.fixture_id == fixture_id)


def _provider(reply: str) -> openai_provider.OpenAICompatibleProvider:
    """A no_tools provider whose model always sends ``reply``."""

    def on_request(request: httpx.Request) -> httpx.Response:
        _ = request
        message = {"role": "assistant", "content": reply}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    endpoint = openai_provider.EvalEndpoint(
        base_url="http://eval.test/v1",
        model="local-model",
        api_key="local",
        temperature=0.0,
        seed=42,
        timeout_s=5.0,
        provider_name="local-model",
    )
    client = httpx.Client(transport=httpx.MockTransport(on_request))
    return openai_provider.OpenAICompatibleProvider(endpoint, track="no_tools", client=client)


def test_en03s_stored_reply_is_truncated_json() -> None:
    reply = _en03_reply()
    assert reply.startswith('{\n  "brief_markdown"')
    assert openai_provider.extract_json(reply) is None
    assert openai_provider.reply_brief(reply) is None


def test_en03s_reply_gets_the_template_on_the_eval_path() -> None:
    reply = _en03_reply()
    provider = _provider(reply)
    fixture = _fixture("en-03")
    answer = provider.answer(fixture)
    assessment, _ = provider._assess(fixture)

    assert answer.prose == render_template_brief(assessment)
    assert "fixture-1" not in answer.prose
    assert provider.last_narrative_source == "deterministic"
    assert provider.last_narrative_reason == UNPARSED_REPLY
    assert provider.last_ungrounded == []
    # What the model proposed is still kept, so it is still scored.
    assert provider.last_model_answer is not None
    assert provider.last_model_answer.prose == reply


@pytest.mark.parametrize("reply", NOT_A_BRIEF)
def test_any_reply_that_is_not_a_brief_gets_the_template(reply: str) -> None:
    provider = _provider(reply)
    answer = provider.answer(_fixture("ps-01"))
    assert answer.prose != reply
    assert provider.last_narrative_source == "deterministic"
    assert provider.last_narrative_reason == UNPARSED_REPLY


def test_a_brief_is_still_published_on_the_eval_path() -> None:
    provider = _provider(GOOD_REPLY)
    answer = provider.answer(_fixture("ps-01"))
    assert answer.prose == GOOD_BRIEF
    assert provider.last_narrative_source == "model"
    assert provider.last_narrative_reason == ""


def test_the_case_records_the_reason_and_replays_unchanged() -> None:
    pack = {fixture.fixture_id: fixture for fixture in eval_run.load_fixtures()}
    fixtures = [pack["en-03"], pack["ps-01"]]
    replies = iter([_en03_reply(), GOOD_REPLY])

    def on_request(request: httpx.Request) -> httpx.Response:
        _ = request
        message = {"role": "assistant", "content": next(replies)}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    provider = _provider("")
    provider._client = httpx.Client(transport=httpx.MockTransport(on_request))
    report = eval_run.run_provider(provider, fixtures)
    unparsed, kept = report["cases"]

    assert unparsed["narrative_source"] == "deterministic"
    assert unparsed["narrative_reason"] == UNPARSED_REPLY
    assert "ungrounded_numerics" not in unparsed
    assert kept["narrative_source"] == "model"
    assert "narrative_reason" not in kept
    assert rescore.replay(report, pack) == report


def test_en03s_reply_is_not_a_brief_on_the_live_path() -> None:
    with pytest.raises(ReplyNotParsedError):
        _narrative_from_response(_en03_reply())


@pytest.mark.parametrize("reply", NOT_A_BRIEF)
def test_any_reply_that_is_not_a_brief_raises_on_the_live_path(reply: str) -> None:
    with pytest.raises(ReplyNotParsedError):
        _narrative_from_response(reply)


def test_a_brief_is_still_read_on_the_live_path() -> None:
    assert _narrative_from_response(GOOD_REPLY) == GOOD_BRIEF


def test_the_unparsed_violation_has_its_own_reason() -> None:
    assert narrative_reason([UNPARSED_REPLY]) == REASON_UNPARSED


class _Completion:
    def __init__(self, content: str) -> None:
        self.content = content


class _Model:
    """A chat model that always replies with fixed text."""

    def __init__(self, content: str) -> None:
        self._content = content

    def bind(self, **kwargs: Any) -> _Model:
        _ = kwargs
        return self

    async def ainvoke(self, messages: Any) -> _Completion:
        _ = messages
        return _Completion(self._content)


async def _sign_with_reply(
    app: FastAPI,
    factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    reply: str,
) -> tuple[dict[str, Any], str]:
    """Plan and confirm with a model that sends ``reply``; return the plan and /metrics."""
    monkeypatch.setattr(ReportService, "_build_model", lambda self: _Model(reply))
    app.state.graph = build_mission_graph(
        GraphDependencies(
            session_factory=factory,
            weather=FakeWeatherService(CALM_WEATHER),  # type: ignore[arg-type]
            report=ReportService(Settings(openai_api_key="sk-test")),
        ),
        InMemorySaver(),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        created = (await client.post("/api/plan", json=_BODY)).json()
        ack = {
            "action": "confirm",
            "actor": "dispatcher-1",
            "inputs_hash": created["assessment"]["inputs_hash"],
        }
        signed = (await client.post(f"/api/plan/{created['thread_id']}/ack", json=ack)).json()
        metrics = (await client.get("/metrics")).text
    return signed, metrics


async def test_en03s_reply_gets_the_template_on_the_live_path(
    app_with_graph: FastAPI,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signed, metrics = await _sign_with_reply(
        app_with_graph, session_factory, monkeypatch, _en03_reply()
    )
    assessment = DeterministicAssessment.model_validate(signed["assessment"])

    assert signed["report"] == render_template_brief(assessment)
    assert "fixture-1" not in signed["report"]
    assert signed["report_source"] == "deterministic"
    assert signed["narrative_source"] == "deterministic"
    assert signed["narrative_reason"] == REASON_UNPARSED
    assert signed["ungrounded_numerics"] == []
    assert f'suas_brief_suppressed_total{{reason="{UNPARSED_REPLY}"}} 1' in metrics


async def test_a_brief_is_still_published_on_the_live_path(
    app_with_graph: FastAPI,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signed, metrics = await _sign_with_reply(
        app_with_graph, session_factory, monkeypatch, GOOD_REPLY
    )

    assert signed["report"] == GOOD_BRIEF
    assert signed["narrative_source"] == "model"
    assert signed["narrative_reason"] == ""
    assert "suas_brief_suppressed_total{" not in metrics
