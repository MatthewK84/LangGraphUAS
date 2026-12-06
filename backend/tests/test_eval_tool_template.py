"""A calculator_tool row measures the model only if the model was shown the tool (#266).

On 2026-12-05 Mistral made no tool call on 32 fixtures, and the zero measured
the chat template in its GGUF, which has no tool syntax: llama.cpp rendered the
tool turn the same with the tool as without it. These tests pin the template the
eval now serves Mistral with, the run block that records which template a run
used, the preflight that refuses to score a model that would never see the
tool, and the id a tool call is sent back under: the template refuses the id
"1" that llama.cpp gives Mistral's calls, so the final turn would fail.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Final

import httpx
import pytest

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent.parent
TEMPLATE: Final[Path] = REPO_ROOT / "eval" / "templates" / "mistral-7b-instruct-v0.3-tools.jinja"
# SHA-256 of the chat_template in tokenizer_config.json of
# mistralai/Mistral-7B-Instruct-v0.3, which this file copies.
UPSTREAM_SHA256: Final[str] = "e16746b40344d6c5b5265988e0328a0bf7277be86f1c335156eae07e29c82826"
UPSTREAM_SYSTEM_LINE: Final[str] = "{%- if loop.last and system_message is defined %}"
SERVED_SYSTEM_LINE: Final[str] = (
    "{%- if message == user_messages[-1] and system_message is defined %}"
)
sys.path.insert(0, str(REPO_ROOT / "eval"))

import openai_provider  # noqa: E402
import run as eval_run  # noqa: E402

DESCRIPTION: Final[str] = str(openai_provider.ASSESS_TOOL["function"]["description"])


def _template_body() -> str:
    """Return the template after its header comment."""
    text = TEMPLATE.read_text(encoding="utf-8")
    return text.split("#}\n", 1)[1]


def test_the_template_presents_tools_with_mistrals_own_tokens() -> None:
    body = _template_body()
    for token in ("[AVAILABLE_TOOLS]", "[/AVAILABLE_TOOLS]", "[TOOL_CALLS]", "[TOOL_RESULTS]"):
        assert token in body, token


def test_the_template_is_upstream_but_for_where_the_system_message_goes() -> None:
    body = _template_body()
    assert body.count(SERVED_SYSTEM_LINE) == 1
    upstream = body.replace(SERVED_SYSTEM_LINE, UPSTREAM_SYSTEM_LINE)
    assert hashlib.sha256(upstream.encode("utf-8")).hexdigest() == UPSTREAM_SHA256


@pytest.mark.parametrize(
    ("plain", "tooled", "expected"),
    [
        ("[INST] hi[/INST]", f"[AVAILABLE_TOOLS] {DESCRIPTION}[INST] hi[/INST]", "presents_tool"),
        ("[INST] hi[/INST]", "[INST] hi[/INST]", "absent"),
        ("[INST] hi[/INST]", "[INST] hi, assess_mission[/INST]", "absent"),
        (None, "[INST] hi[/INST]", "unchecked"),
    ],
)
def test_a_tool_turn_is_classified_by_whether_the_definition_was_rendered(
    plain: str | None, tooled: str | None, expected: str
) -> None:
    assert openai_provider.classify_tool_turn(plain, tooled) == expected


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


def _server(presents: bool | None, paths: list[str]) -> httpx.Client:
    """A server whose /apply-template shows tools, ignores them, or does not exist."""

    def on_request(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if presents is None:
            return httpx.Response(404)
        body = json.loads(request.content.decode("utf-8"))
        prompt = " ".join(str(message["content"]) for message in body["messages"])
        if presents and body.get("tools"):
            prompt = json.dumps(body["tools"]) + prompt
        return httpx.Response(200, json={"prompt": prompt})

    return httpx.Client(transport=httpx.MockTransport(on_request))


def _provider(
    track: str, presents: bool | None, paths: list[str]
) -> openai_provider.OpenAICompatibleProvider:
    return openai_provider.OpenAICompatibleProvider(
        _endpoint(), track=track, client=_server(presents, paths)
    )


@pytest.mark.parametrize(
    ("presents", "expected"),
    [(True, "presents_tool"), (False, "absent"), (None, "unchecked")],
)
def test_the_preflight_renders_the_tool_turn_through_apply_template(
    presents: bool | None, expected: str
) -> None:
    paths: list[str] = []
    fixture = eval_run.load_fixtures()[0]
    verdict = _provider("calculator_tool", presents, paths).tool_turn_check(fixture)
    assert verdict == expected
    assert set(paths) == {"/apply-template"}


def test_a_run_whose_model_would_never_see_the_tool_is_refused() -> None:
    paths: list[str] = []
    providers: list[Any] = [_provider("calculator_tool", False, paths)]
    with pytest.raises(SystemExit, match="never see the tool"):
        eval_run._check_tool_turns(providers, eval_run.load_fixtures()[:1])


def test_the_preflight_runs_only_on_calculator_tool() -> None:
    paths: list[str] = []
    providers: list[Any] = [
        _provider("no_tools", False, paths),
        _provider("unaided", False, paths),
        _provider("calculator_tool", True, paths),
        eval_run.OracleProvider("calculator_tool"),
    ]
    checks = eval_run._check_tool_turns(providers, eval_run.load_fixtures()[:1])
    assert checks == {"calculator_tool": "presents_tool"}
    assert len(paths) == 2


def _calling_server(call: dict[str, Any], posted: list[dict[str, Any]]) -> httpx.Client:
    """A server that answers the tool turn with ``call`` and the final turn with a brief."""

    def on_request(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        posted.append(body)
        message: dict[str, Any] = {"role": "assistant", "content": '{"brief_markdown": "Hold."}'}
        if "tools" in body:
            message = {"role": "assistant", "content": "", "tool_calls": [call]}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    return httpx.Client(transport=httpx.MockTransport(on_request))


# llama.cpp's id for a Mistral call, other servers' styles, and no id at all.
@pytest.mark.parametrize("server_id", ["1", "call-1", "call_abcdefghijklmnop", None])
def test_the_call_goes_back_under_an_id_mistrals_template_accepts(
    server_id: str | None,
) -> None:
    call: dict[str, Any] = {
        "type": "function",
        "function": {"name": "assess_mission", "arguments": "{}"},
    }
    if server_id is not None:
        call["id"] = server_id
    posted: list[dict[str, Any]] = []
    provider = openai_provider.OpenAICompatibleProvider(
        _endpoint(), track="calculator_tool", client=_calling_server(call, posted)
    )
    provider.answer(eval_run.load_fixtures()[0])

    _, _, sent_call, sent_result = posted[1]["messages"]
    ids = [sent_call["tool_calls"][0]["id"], sent_result["tool_call_id"]]
    assert ids == [openai_provider.TOOL_CALL_ID] * 2
    # Mistral's template raises unless the id is nine characters long.
    assert len(openai_provider.TOOL_CALL_ID) == 9
    assert openai_provider.TOOL_CALL_ID.isalnum()
    assert sent_call["tool_calls"][0]["function"] == call["function"]


def _env(**extra: str) -> dict[str, str]:
    return {"SUAS_EVAL_BASE_URL": "http://eval.test/v1", "SUAS_EVAL_MODEL": "m", **extra}


def test_the_run_block_records_the_template_by_path_and_hash() -> None:
    endpoint = openai_provider.load_endpoint(_env(SUAS_EVAL_CHAT_TEMPLATE=str(TEMPLATE)))
    record = openai_provider.endpoint_metadata(
        endpoint, wall_time_s=1.0, tool_turn="presents_tool"
    )
    assert record["chat_template"] == {
        "file": "eval/templates/mistral-7b-instruct-v0.3-tools.jinja",
        "sha256": hashlib.sha256(TEMPLATE.read_bytes()).hexdigest(),
    }
    assert record["tool_turn"] == "presents_tool"


def test_a_run_without_a_template_file_records_none_and_no_tool_turn() -> None:
    record = openai_provider.endpoint_metadata(
        openai_provider.load_endpoint(_env()), wall_time_s=1.0
    )
    assert record["chat_template"] == {"file": "", "sha256": ""}
    assert "tool_turn" not in record


def test_a_template_path_that_cannot_be_read_stops_the_run_before_scoring(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing.jinja"
    with pytest.raises(ValueError, match="SUAS_EVAL_CHAT_TEMPLATE"):
        openai_provider.load_endpoint(_env(SUAS_EVAL_CHAT_TEMPLATE=str(missing)))
