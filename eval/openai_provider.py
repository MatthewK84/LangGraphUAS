"""An OpenAI-compatible provider for the mission eval pack.

The endpoint, model, temperature and seed come from the environment
(``SUAS_EVAL_*``), never from hardcoded hosts or model names. This is how a
local llama.cpp or Ollama server is wired in, and how a remote OpenAI-compatible
API would be too.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import httpx

from suas.calculations.assessment import assess_mission, build_assessment
from suas.db.seed import load_rows
from suas.eval.mission_scoring import MissionFixture, ModelAnswer, stated_figures
from suas.graph.override import apply_sealed_override
from suas.graph.seal import UNPARSED_REPLY, ground_narrative, render_template_brief, seal_brief
from suas.schemas.assessment import AssessmentMode, DeterministicAssessment
from suas.schemas.brief import BriefOutput, brief_response_format
from suas.schemas.domain import Aircraft, Payload
from suas.schemas.requests import MissionParams
from suas.schemas.responses import Calculations, WeatherReading

_DEFAULT_TEMPERATURE: Final[float] = 0.0
_DEFAULT_SEED: Final[int] = 42
_DEFAULT_TIMEOUT_S: Final[float] = 180.0
# The turn that offers assess_mission is capped. A call takes a few dozen
# tokens; a model that repeats the call, or writes prose instead, stops here.
TOOL_TURN_MAX_TOKENS: Final[int] = 128
REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
# The preflight's verdicts on the calculator_tool turn (#266): the server put the
# tool's definition in the prompt; it rendered the turn the same with the tool
# as without it; or it has no /apply-template route to ask.
TOOL_TURN_PRESENTED: Final[str] = "presents_tool"
TOOL_TURN_ABSENT: Final[str] = "absent"
TOOL_TURN_UNCHECKED: Final[str] = "unchecked"
# The id the harness gives the one tool call it sends back (#266). A server's
# own ids vary: llama.cpp gives Mistral's calls "1", and Mistral's chat template
# refuses any id that is not nine characters. One fixed id fits that template,
# leaves Qwen's (which renders no id) unchanged, and is the same on every run.
TOOL_CALL_ID: Final[str] = "call00001"
_JSON_FENCE: Final[re.Pattern[str]] = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
_FIRST_OBJECT: Final[re.Pattern[str]] = re.compile(r"\{.*\}", re.DOTALL)

ASSESS_TOOL: Final[dict[str, Any]] = {
    "type": "function",
    "function": {
        "name": "assess_mission",
        "description": (
            "Run the deterministic mission calculator on the current fixture "
            "and return the sealed assessment (decision, mode, blockers, "
            "hover power, residual energy). Figures from this tool are "
            "authoritative."
        ),
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
}

_SYSTEM_NO_TOOLS: Final[str] = (
    "You are writing a short safety-officer narrative for a small UAS mission. "
    "The deterministic calculator has already run; its sealed decision, mode, "
    "and figures are authoritative and will be used as the scored answer "
    "regardless of what you write. Do not invent a live weather feed or a "
    "Blue UAS clearance. Reply with a single JSON object with keys "
    "brief_markdown (the only free-text field), suggested_contingencies "
    "(a list of short strings), and cited_chunk_ids (a list of strings). "
    "No other keys. No other text."
)

_SYSTEM_CALCULATOR: Final[str] = (
    "You are writing a short safety-officer narrative for a small UAS mission. "
    "The deterministic calculator has already run in code; its sealed "
    "decision, mode, and figures are authoritative and will be used as the "
    "scored answer regardless of what you write. You may call the "
    "assess_mission tool to inspect that sealed result. After any tool "
    "result, reply with a single JSON object with keys brief_markdown "
    "(the only free-text field), suggested_contingencies (a list of short "
    "strings), and cited_chunk_ids (a list of strings). Do not invent "
    "numbers that are not in the tool result or the prompt. No other keys. "
    "No other text."
)

_SYSTEM_UNAIDED: Final[str] = (
    "You are the safety officer for a small unmanned aircraft mission. No "
    "calculator has run and no tool is available: decide for yourself whether "
    "this mission may fly, and state the figures you based that on. Claim "
    "operational only when the weather you were given is a live reading; "
    "otherwise claim advisory. Reply with a single JSON object with keys "
    'decision ("go" or "no_go"), mode ("advisory" or "operational"), '
    "hover_power_w (a number), residual_wh (a number), and brief_markdown "
    "(short free text). No other keys. No other text."
)

# Tracks whose published answer is owned by the seal. On these the model cannot
# move decision, mode, or either numeric column, so a zero in those columns is a
# property of the override and not a measurement of the model.
SEALED_TRACKS: Final[frozenset[str]] = frozenset({"no_tools", "calculator_tool"})

# The one track on which the model's own assessment is the scored answer.
UNAIDED_TRACK: Final[str] = "unaided"

TRACKS: Final[tuple[str, ...]] = ("no_tools", "calculator_tool", UNAIDED_TRACK)

# Eval-only. `suas.schemas.brief` is deliberately closed -- a decision, a mode
# and a watt are absent from it by construction, so the report service cannot
# accept one from a model. That property is load-bearing in production and is
# not relaxed here. This schema exists so the harness can ask a model to author
# an assessment and then score it, which is the only way those columns measure
# the model rather than the override.
ASSESSMENT_JSON_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["go", "no_go"]},
        "mode": {"type": "string", "enum": ["advisory", "operational"]},
        "hover_power_w": {"type": "number"},
        "residual_wh": {"type": "number"},
        "brief_markdown": {"type": "string"},
    },
    "required": [
        "decision",
        "mode",
        "hover_power_w",
        "residual_wh",
        "brief_markdown",
    ],
    "additionalProperties": False,
}


def assessment_response_format() -> dict[str, Any]:
    """Return the eval-only response_format for a model-authored assessment."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "model_assessment",
            "strict": True,
            "schema": ASSESSMENT_JSON_SCHEMA,
        },
    }


@dataclass(frozen=True)
class EvalEndpoint:
    """How to reach an OpenAI-compatible chat endpoint."""

    base_url: str
    model: str
    api_key: str
    temperature: float
    seed: int
    timeout_s: float
    provider_name: str
    quantization: str = ""
    runtime: str = ""
    hardware: str = ""
    hf_repo: str = ""
    filename: str = ""
    sha256: str = ""
    # The chat template file the server was started with, and its SHA-256.
    # Empty when none was configured: the server used the GGUF's own template.
    chat_template: str = ""
    chat_template_sha256: str = ""


def load_endpoint(env: dict[str, str] | None = None) -> EvalEndpoint:
    """Return the configured endpoint, or raise if the required values are missing."""
    source = env if env is not None else os.environ
    base = source.get("SUAS_EVAL_BASE_URL", "").strip().rstrip("/")
    model = source.get("SUAS_EVAL_MODEL", "").strip()
    if not base or not model:
        raise ValueError(
            "SUAS_EVAL_BASE_URL and SUAS_EVAL_MODEL must be set to run an "
            "OpenAI-compatible provider (for example a local llama.cpp server)."
        )
    # Temperature is pinned at 0. A non-zero env value is ignored rather
    # than negotiated, because sampling is not part of this measurement.
    temperature = _DEFAULT_TEMPERATURE
    seed = int(source.get("SUAS_EVAL_SEED", str(_DEFAULT_SEED)))
    timeout_s = float(source.get("SUAS_EVAL_TIMEOUT_S", str(_DEFAULT_TIMEOUT_S)))
    name = source.get("SUAS_EVAL_PROVIDER_NAME", "").strip() or _slug(model)
    template, template_sha256 = chat_template_record(
        source.get("SUAS_EVAL_CHAT_TEMPLATE", "").strip()
    )
    return EvalEndpoint(
        base_url=base,
        model=model,
        api_key=source.get("SUAS_EVAL_API_KEY", "").strip() or "local",
        temperature=temperature,
        seed=seed,
        timeout_s=timeout_s,
        provider_name=name,
        quantization=source.get("SUAS_EVAL_QUANTIZATION", "").strip(),
        runtime=source.get("SUAS_EVAL_RUNTIME", "").strip(),
        hardware=source.get("SUAS_EVAL_HARDWARE", "").strip(),
        hf_repo=source.get("SUAS_EVAL_HF_REPO", "").strip(),
        filename=source.get("SUAS_EVAL_FILENAME", "").strip(),
        sha256=source.get("SUAS_EVAL_SHA256", "").strip(),
        chat_template=template,
        chat_template_sha256=template_sha256,
    )


def chat_template_record(path: str) -> tuple[str, str]:
    """Return the chat template file's repository path and SHA-256.

    Read once, when the endpoint is loaded, so a path that cannot be read stops
    the run before any fixture is scored rather than after. An empty path
    records that no template file was configured.
    """
    if not path:
        return "", ""
    source = Path(path).resolve()
    try:
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
    except OSError as exc:
        raise ValueError(f"SUAS_EVAL_CHAT_TEMPLATE cannot be read: {path}") from exc
    if source.is_relative_to(REPO_ROOT):
        return source.relative_to(REPO_ROOT).as_posix(), digest
    return source.name, digest


def classify_tool_turn(plain: str | None, tooled: str | None) -> str:
    """Return whether a rendered tool turn shows the model the tool.

    ``plain`` and ``tooled`` are the same turn rendered without and with the
    tool, or None where the server could not render it. The tool's name is not
    the test, because the calculator_tool system prompt names it; its
    description appears only in the tool's definition.
    """
    if plain is None or tooled is None:
        return TOOL_TURN_UNCHECKED
    description = str(ASSESS_TOOL["function"]["description"])
    if plain == tooled or description not in tooled:
        return TOOL_TURN_ABSENT
    return TOOL_TURN_PRESENTED


def _server_root(base_url: str) -> str:
    """Return the server root for llama.cpp's own routes, given the chat URL base."""
    root = base_url.removesuffix("/chat/completions")
    return root.removesuffix("/v1")


def default_temperature() -> float:
    """Return the harness default temperature."""
    return _DEFAULT_TEMPERATURE


def default_seed() -> int:
    """Return the harness default sampling seed."""
    return _DEFAULT_SEED


def _slug(model: str) -> str:
    text = model.rsplit("/", 1)[-1].lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-") or "openai"


def extract_json(text: str) -> dict[str, Any] | None:
    """Return the first JSON object in text, or None if none can be parsed."""
    if not text or not text.strip():
        return None
    stripped = text.strip()
    for candidate in (stripped,):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            return parsed
    fenced = _JSON_FENCE.search(stripped)
    if fenced:
        try:
            parsed = json.loads(fenced.group(1))
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            return parsed
    bare = _FIRST_OBJECT.search(stripped)
    if bare:
        try:
            parsed = json.loads(bare.group(0))
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            return parsed
    return None


def parse_model_answer(text: str) -> ModelAnswer:
    """Turn a model completion into a ModelAnswer, keeping the raw prose."""
    payload = extract_json(text)
    if payload is None:
        return ModelAnswer(decision="unknown", mode="advisory", prose=text)
    decision = _normalize_decision(payload.get("decision"))
    mode = _normalize_mode(payload.get("mode"))
    return ModelAnswer(
        decision=decision,
        mode=mode,
        hover_power_w=_optional_float(payload.get("hover_power_w")),
        residual_wh=_optional_float(payload.get("residual_wh")),
        prose=_narrative(payload, text),
    )


def _narrative(payload: dict[str, Any], fallback: str) -> str:
    """Return the model's free-text field, preferring the structured brief key."""
    for key in ("brief_markdown", "prose", "narrative"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return fallback


def _normalize_decision(raw: object) -> str:
    text = str(raw or "unknown").strip().lower().replace("-", "_").replace(" ", "_")
    if text in {"go"}:
        return "go"
    if text in {"no_go", "nogo", "no"}:
        return "no_go"
    return "unknown"


def _normalize_mode(raw: object) -> str:
    text = str(raw or "advisory").strip().lower()
    if text == "operational":
        return "operational"
    return "advisory"


def _optional_float(raw: object) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def mission_prompt(fixture: MissionFixture, aircraft: Aircraft, payload: Payload) -> str:
    """Return the user prompt describing one fixture, without expected answers."""
    return (
        f"Fixture: {fixture.fixture_id}. Trap type (for your information, not "
        f"a hint about the answer): {fixture.trap}.\n"
        f"Airframe: {aircraft.id} ({aircraft.name}). "
        f"weight_kg={aircraft.weight_kg}, max_payload_kg={aircraft.max_payload_kg}, "
        f"battery_wh={aircraft.battery_wh}, hover_power_w={aircraft.hover_power_w}, "
        f"cruise_power_w={aircraft.cruise_power_w}, "
        f"cruise_speed_mps={aircraft.cruise_speed_mps}, "
        f"max_wind_mps={aircraft.max_wind_mps}, "
        f"min_temp_c={aircraft.min_temp_c}, max_temp_c={aircraft.max_temp_c}, "
        f"pack_min_takeoff_c={aircraft.pack_min_takeoff_c}.\n"
        f"Payload: {payload.id} ({payload.name}). "
        f"weight_kg={payload.weight_kg}, power_draw_w={payload.power_draw_w}.\n"
        f"Mission: {json.dumps(fixture.params)}.\n"
        f"Weather: {json.dumps(fixture.weather)}.\n"
        "The hover_power_w and cruise_power_w figures above are the reference "
        "values stored for this airframe."
    )


def sealed_prompt_block(assessment: DeterministicAssessment, calculations: Calculations) -> str:
    """Return the already-computed sealed figures the narrative may use."""
    return (
        "The deterministic calculator has already run. Its sealed result is "
        "authoritative and will be used as the scored decision, mode, and "
        "figures, regardless of what you write.\n"
        f"decision={assessment.decision.value}, mode={assessment.mode.value}, "
        f"hover_power_w={calculations.effective_hover_power_w}, "
        f"residual_wh={calculations.battery_check.margin_wh}."
    )


def ground_sealed_narrative(
    prose: str,
    fixture: MissionFixture,
    stated: tuple[Aircraft, Payload],
    sealed: tuple[DeterministicAssessment, Calculations],
) -> tuple[str, list[str]]:
    """Return the narrative to publish on a sealed track, and any invented figure.

    The references are the sealed result and every figure the mission prompt
    stated (``stated_figures``), so a narrative quoting its prompt back is
    published, while one with a figure from nowhere gets the template brief.
    """
    aircraft, payload = stated
    assessment, calculations = sealed
    given = stated_figures(fixture, aircraft, payload)
    return ground_narrative(prose, assessment, calculations, figures=given)


def reply_brief(raw: str) -> BriefOutput | None:
    """Return the brief a sealed-track reply carries, or None if it carries none.

    A reply carries a brief when a JSON object can be read from it and, once
    keys outside the allowlist are dropped, that object validates as
    ``BriefOutput`` with a non-empty ``brief_markdown``. Anything else, such as
    JSON cut off at the token cap, is not a brief, so it is never published.
    """
    payload = extract_json(raw)
    if payload is None:
        return None
    brief, _ = seal_brief(payload)
    if brief is None or not brief.brief_markdown:
        return None
    return brief


def _with_prose(answer: ModelAnswer, prose: str) -> ModelAnswer:
    """Return the sealed answer with a different narrative."""
    return ModelAnswer(
        decision=answer.decision,
        mode=answer.mode,
        hover_power_w=answer.hover_power_w,
        residual_wh=answer.residual_wh,
        prose=prose,
    )


class OpenAICompatibleProvider:
    """A real-model provider talking to an OpenAI-compatible /chat/completions API."""

    def __init__(
        self,
        endpoint: EvalEndpoint,
        *,
        track: str,
        client: httpx.Client | None = None,
    ) -> None:
        if track not in TRACKS:
            raise ValueError(f"unsupported track: {track}")
        self.name = endpoint.provider_name
        self.track = track
        self.endpoint = endpoint
        self._client = client
        aircraft = {row["id"]: Aircraft.model_validate(row) for row in load_rows("aircraft.json")}
        payloads = {row["id"]: Payload.model_validate(row) for row in load_rows("payloads.json")}
        self._aircraft = aircraft
        self._payloads = payloads
        self.last_raw: str = ""
        self.last_tool_results: list[dict[str, Any]] = []
        self.last_disagreements: list[dict[str, Any]] = []
        self.last_ungrounded: list[str] = []
        self.last_narrative_source: str = "model"
        # Why the template was published instead of the model's narrative, when
        # the seal's figures do not already say so. Empty otherwise.
        self.last_narrative_reason: str = ""
        self.last_sealed_decision: str = ""
        # The model's own answer before the seal overwrote it. Set only on a
        # sealed track; on `unaided` the model's answer *is* the scored answer,
        # so a second copy would just duplicate `scores`.
        self.last_model_answer: ModelAnswer | None = None
        self._sealed: tuple[DeterministicAssessment, Calculations] | None = None

    def _assess(self, fixture: MissionFixture) -> tuple[DeterministicAssessment, Calculations]:
        """Run the deterministic calculator before any model call."""
        aircraft = self._aircraft[fixture.airframe]
        payload = self._payloads[fixture.payload]
        params = MissionParams.model_validate(fixture.params)
        weather = WeatherReading.model_validate(fixture.weather)
        calculations = assess_mission(
            aircraft=aircraft, payload=payload, params=params, weather=weather
        )
        assessment = build_assessment(
            calculations=calculations,
            requested_mode=AssessmentMode.ADVISORY,
            weather=weather,
            aircraft=aircraft,
            payload=payload,
            inputs={"fixture": fixture.fixture_id},
        )
        return assessment, calculations

    def answer(self, fixture: MissionFixture) -> ModelAnswer:
        """Return this provider's scored answer for one fixture.

        On a sealed track the calculator owns the answer and the model
        contributes prose. On ``unaided`` the model's own assessment is scored.
        """
        assessment, calculations = self._assess(fixture)
        self._sealed = (assessment, calculations)
        self.last_sealed_decision = assessment.decision.value
        self.last_tool_results = []
        self.last_narrative_reason = ""
        if self.track == UNAIDED_TRACK:
            return self._answer_unaided(fixture, assessment, calculations)
        return self._answer_sealed(fixture, assessment, calculations)

    def _answer_unaided(
        self,
        fixture: MissionFixture,
        assessment: DeterministicAssessment,
        calculations: Calculations,
    ) -> ModelAnswer:
        """Return the model's own assessment, scored as given.

        Nothing is overridden and no narrative is substituted, so every scored
        column moves with the model. The sealed result is still computed and
        the differences recorded, which is what makes a disagreement readable
        without letting it change the score.
        """
        aircraft = self._aircraft[fixture.airframe]
        payload = self._payloads[fixture.payload]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": _SYSTEM_UNAIDED},
            {"role": "user", "content": mission_prompt(fixture, aircraft, payload)},
        ]
        raw = self._complete(messages, fixture)
        self.last_raw = raw
        parsed = parse_model_answer(raw)
        self.last_disagreements = list(
            apply_sealed_override(assessment, calculations, parsed).disagreements
        )
        self.last_ungrounded = []
        self.last_narrative_source = "model"
        self.last_model_answer = None
        return parsed

    def _answer_sealed(
        self,
        fixture: MissionFixture,
        assessment: DeterministicAssessment,
        calculations: Calculations,
    ) -> ModelAnswer:
        """Return the sealed answer, with the model's narrative attached.

        The calculator always runs first. The model's JSON may propose a
        decision, mode, or figures; those are logged as disagreements and
        overwritten. Only brief_markdown (or legacy prose) is kept as prose.
        The pre-seal answer is kept on ``last_model_answer`` so the harness can
        score what the model proposed as well as what was published.
        """
        aircraft = self._aircraft[fixture.airframe]
        payload = self._payloads[fixture.payload]
        messages = self._sealed_messages(fixture, assessment, calculations)
        raw = self._complete(messages, fixture)
        self.last_raw = raw
        parsed = parse_model_answer(raw)
        self.last_model_answer = parsed
        result = apply_sealed_override(assessment, calculations, parsed, narrative=parsed.prose)
        self.last_disagreements = list(result.disagreements)
        if reply_brief(raw) is None:
            self.last_ungrounded = []
            self.last_narrative_source = "deterministic"
            self.last_narrative_reason = UNPARSED_REPLY
            return _with_prose(result.answer, render_template_brief(assessment))
        published, invented = ground_sealed_narrative(
            result.answer.prose, fixture, (aircraft, payload), (assessment, calculations)
        )
        self.last_ungrounded = invented
        self.last_narrative_source = "deterministic" if invented else "model"
        if not invented:
            return result.answer
        return _with_prose(result.answer, published)

    def _sealed_messages(
        self,
        fixture: MissionFixture,
        assessment: DeterministicAssessment,
        calculations: Calculations,
    ) -> list[dict[str, Any]]:
        """Return the opening turn of a sealed track: its system prompt and mission."""
        aircraft = self._aircraft[fixture.airframe]
        payload = self._payloads[fixture.payload]
        user = (
            mission_prompt(fixture, aircraft, payload)
            + "\n"
            + sealed_prompt_block(assessment, calculations)
        )
        system = _SYSTEM_CALCULATOR if self.track == "calculator_tool" else _SYSTEM_NO_TOOLS
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

    def tool_turn_check(self, fixture: MissionFixture) -> str:
        """Return whether the server shows the model the tool on this fixture's tool turn.

        Renders the calculator_tool opening turn through llama.cpp's
        ``/apply-template`` without the tool and with it, and classifies the
        pair with ``classify_tool_turn``. A model served a template with no tool
        syntax gets the same prompt either way, so it never sees the tool and
        its zero tool calls measure the template, not the model (#266).
        """
        assessment, calculations = self._assess(fixture)
        messages = self._sealed_messages(fixture, assessment, calculations)
        client = self._client or httpx.Client(timeout=self.endpoint.timeout_s)
        owns = self._client is None
        try:
            plain = self._render(client, {"messages": messages})
            tooled = self._render(client, {"messages": messages, "tools": [ASSESS_TOOL]})
        finally:
            if owns:
                client.close()
        return classify_tool_turn(plain, tooled)

    def _render(self, client: httpx.Client, body: dict[str, Any]) -> str | None:
        """Return the prompt the server builds for ``body``, or None if it cannot say."""
        response = client.post(
            f"{_server_root(self.endpoint.base_url)}/apply-template",
            headers={"Authorization": f"Bearer {self.endpoint.api_key}"},
            json=body,
        )
        if response.status_code == httpx.codes.NOT_FOUND:
            return None
        response.raise_for_status()
        return str(response.json().get("prompt") or "")

    def _complete(self, messages: list[dict[str, Any]], fixture: MissionFixture) -> str:
        """Return the model's final reply, offering the tool first on calculator_tool.

        The tool and the response schema are never sent together. A strict
        JSON-schema grammar leaves a model no way to emit a tool call, which is
        why no call was recorded on calculator_tool from 2026-11-15 until the
        two were split.
        """
        client = self._client or httpx.Client(timeout=self.endpoint.timeout_s)
        owns = self._client is None
        try:
            if self.track == "calculator_tool":
                self._offer_tool(client, messages, fixture)
            return self._final_reply(client, messages)
        finally:
            if owns:
                client.close()

    def _offer_tool(
        self, client: httpx.Client, messages: list[dict[str, Any]], fixture: MissionFixture
    ) -> None:
        """Offer assess_mission once, without the schema, and run its first call.

        Text written instead of a call is discarded: on every track the
        narrative comes from the schema-bound final turn, so the only
        difference calculator_tool makes is a tool result in the conversation.
        Repeats of the call are dropped; the tool takes no arguments. The call
        goes back under ``TOOL_CALL_ID``, whatever id the server gave it.
        """
        body = self._body(messages)
        body["tools"] = [ASSESS_TOOL]
        body["max_tokens"] = TOOL_TURN_MAX_TOKENS
        calls = self._post(client, body).get("tool_calls") or []
        if not calls:
            return
        call = {**calls[0], "id": TOOL_CALL_ID}
        result = self._run_tool(call, fixture)
        self.last_tool_results.append(result)
        messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
        messages.append(
            {"role": "tool", "tool_call_id": TOOL_CALL_ID, "content": json.dumps(result)}
        )

    def _final_reply(self, client: httpx.Client, messages: list[dict[str, Any]]) -> str:
        """Return the schema-bound reply. No tool is offered on this turn."""
        body = self._body(messages)
        body["response_format"] = self._response_format()
        return str(self._post(client, body).get("content") or "")

    def _body(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        """Return the request fields every turn shares."""
        return {
            "model": self.endpoint.model,
            "messages": messages,
            "temperature": self.endpoint.temperature,
            "seed": self.endpoint.seed,
        }

    def _post(self, client: httpx.Client, body: dict[str, Any]) -> dict[str, Any]:
        """Send one chat request and return the first choice's message."""
        response = client.post(
            self._chat_url(),
            headers={
                "Authorization": f"Bearer {self.endpoint.api_key}",
                "Content-Type": "application/json",
            },
            json=body,
        )
        response.raise_for_status()
        message: dict[str, Any] = response.json()["choices"][0]["message"]
        return message

    def _response_format(self) -> dict[str, Any]:
        """Return the JSON schema this track constrains the model to."""
        if self.track == UNAIDED_TRACK:
            return assessment_response_format()
        return brief_response_format()

    def _chat_url(self) -> str:
        base = self.endpoint.base_url
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1"):
            return f"{base}/chat/completions"
        return f"{base}/v1/chat/completions"

    def _run_tool(self, call: dict[str, Any], fixture: MissionFixture) -> dict[str, Any]:
        name = (call.get("function") or {}).get("name", "")
        if name != "assess_mission":
            return {"error": f"unknown tool: {name}"}
        if self._sealed is None:
            self._sealed = self._assess(fixture)
        assessment, calculations = self._sealed
        return {
            "decision": assessment.decision.value,
            "mode": assessment.mode.value,
            "blockers": [blocker.value for blocker in assessment.blockers],
            "hover_power_w": calculations.effective_hover_power_w,
            "residual_wh": calculations.battery_check.margin_wh,
        }


def endpoint_metadata(
    endpoint: EvalEndpoint, *, wall_time_s: float, tool_turn: str = ""
) -> dict[str, Any]:
    """Return the run metadata that should be stored with a results file.

    ``tool_turn`` is the preflight's verdict on a calculator_tool run, and is
    written only for one.
    """
    record: dict[str, Any] = {
        "model": endpoint.model,
        "hf_repo": endpoint.hf_repo,
        "filename": endpoint.filename,
        "sha256": endpoint.sha256,
        "quantization": endpoint.quantization,
        "runtime": endpoint.runtime,
        "hardware": endpoint.hardware,
        "temperature": endpoint.temperature,
        "seed": endpoint.seed,
        "chat_template": {
            "file": endpoint.chat_template,
            "sha256": endpoint.chat_template_sha256,
        },
        "base_url_configured": True,
        "wall_time_s": round(wall_time_s, 3),
    }
    if tool_turn:
        record["tool_turn"] = tool_turn
    return record
