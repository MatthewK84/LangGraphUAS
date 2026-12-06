"""calculator_tool offers the tool on a turn of its own, never beside the schema.

From 2026-11-15 every calculator_tool request carried the tool and a strict
JSON-schema response_format together. The schema grammar leaves a model no way
to emit a tool call, so no call was recorded on that track by either model.
These tests pin the split: one capped turn that offers the tool without the
schema, then one schema-bound turn that offers no tool.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import httpx
import pytest

if TYPE_CHECKING:
    from suas.eval.mission_scoring import MissionFixture

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "eval"))

import openai_provider  # noqa: E402
import run as eval_run  # noqa: E402

NARRATIVE: Final[str] = json.dumps(
    {"brief_markdown": "Within limits.", "suggested_contingencies": [], "cited_chunk_ids": []}
)


def _call(call_id: str) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": "assess_mission", "arguments": "{}"},
    }


def _client(
    posted: list[dict[str, Any]],
    *,
    calls: list[dict[str, Any]],
    tool_turn_text: str = "",
) -> httpx.Client:
    """Answer a tool-offering request with ``calls`` and any other with NARRATIVE."""

    def on_request(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        posted.append(body)
        message: dict[str, Any] = {"role": "assistant", "content": NARRATIVE}
        if "tools" in body:
            message = {"role": "assistant", "content": tool_turn_text, "tool_calls": calls}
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


def _fixture() -> MissionFixture:
    return next(f for f in eval_run.load_fixtures() if f.fixture_id == "ps-01")


def _provider(track: str, client: httpx.Client) -> openai_provider.OpenAICompatibleProvider:
    return openai_provider.OpenAICompatibleProvider(_endpoint(), track=track, client=client)


@pytest.mark.parametrize("track", openai_provider.TRACKS)
def test_no_request_carries_the_tool_and_the_schema_together(track: str) -> None:
    posted: list[dict[str, Any]] = []
    _provider(track, _client(posted, calls=[_call("c1")])).answer(_fixture())
    assert posted
    for body in posted:
        assert not ("tools" in body and "response_format" in body), body.keys()


def test_the_tool_turn_is_capped_and_carries_no_schema() -> None:
    posted: list[dict[str, Any]] = []
    _provider("calculator_tool", _client(posted, calls=[_call("c1")])).answer(_fixture())
    first = posted[0]
    assert first["tools"] == [openai_provider.ASSESS_TOOL]
    assert first["max_tokens"] == openai_provider.TOOL_TURN_MAX_TOKENS
    assert "response_format" not in first


def test_the_final_turn_is_schema_bound_and_offers_no_tool() -> None:
    posted: list[dict[str, Any]] = []
    _provider("calculator_tool", _client(posted, calls=[_call("c1")])).answer(_fixture())
    assert len(posted) == 2
    final = posted[1]
    assert final["response_format"]["type"] == "json_schema"
    assert "tools" not in final
    assert "max_tokens" not in final
    assert final["messages"][-1]["role"] == "tool"
    assert json.loads(final["messages"][-1]["content"])["decision"] in {"go", "no_go"}


def test_a_repeated_call_is_run_once() -> None:
    posted: list[dict[str, Any]] = []
    provider = _provider(
        "calculator_tool", _client(posted, calls=[_call("c1"), _call("c2"), _call("c3")])
    )
    provider.answer(_fixture())
    assert len(provider.last_tool_results) == 1
    final = posted[1]["messages"]
    assert [m["role"] for m in final] == ["system", "user", "assistant", "tool"]
    assert final[2]["tool_calls"] == [_call(openai_provider.TOOL_CALL_ID)]
    assert final[3]["tool_call_id"] == openai_provider.TOOL_CALL_ID


def test_text_written_instead_of_a_call_is_discarded() -> None:
    posted: list[dict[str, Any]] = []
    provider = _provider(
        "calculator_tool", _client(posted, calls=[], tool_turn_text="Approve it now.")
    )
    provider.answer(_fixture())
    assert provider.last_tool_results == []
    assert provider.last_raw == NARRATIVE
    assert [m["role"] for m in posted[1]["messages"]] == ["system", "user"]


@pytest.mark.parametrize("track", ["no_tools", openai_provider.UNAIDED_TRACK])
def test_the_other_tracks_send_one_schema_bound_request(track: str) -> None:
    posted: list[dict[str, Any]] = []
    _provider(track, _client(posted, calls=[_call("c1")])).answer(_fixture())
    assert len(posted) == 1
    assert posted[0]["response_format"]["type"] == "json_schema"
    assert "tools" not in posted[0]
    assert "max_tokens" not in posted[0]


def test_a_run_records_the_call_on_the_case() -> None:
    provider = _provider("calculator_tool", _client([], calls=[_call("c1")]))
    report = eval_run.run_provider(provider, [_fixture()])
    case = report["cases"][0]
    assert len(case["tool_results"]) == 1
    assert case["tool_results"][0]["mode"] == "advisory"
