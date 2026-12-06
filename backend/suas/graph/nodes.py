"""Graph nodes.

Each node is produced by a factory that closes over its dependencies, so nodes
carry no global state and are individually testable. Nodes return only the state
keys they update, which LangGraph merges into the running state.
"""

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Final

from langgraph.types import interrupt

from suas.calculations.assessment import (
    assess_mission,
    build_assessment,
    insufficient_data_assessment,
    is_mission_viable,
)
from suas.db.corpus import has_open_quarantine
from suas.db.repository import get_aircraft, get_payload
from suas.errors import ReplyNotParsedError, ReportGenerationError, SuasError
from suas.graph.dependencies import GraphDependencies
from suas.graph.seal import (
    UNPARSED_REPLY,
    figures_from_mapping,
    find_contradiction,
    ground_narrative,
    render_template_brief,
)
from suas.graph.state import MissionState
from suas.logging_config import annotate_trace
from suas.rag.retrieve import retrieve
from suas.schemas.assessment import AssessmentMode, DeterministicAssessment
from suas.schemas.domain import Aircraft, Payload
from suas.schemas.requests import MissionParams
from suas.schemas.responses import Calculations, WeatherReading

logger: Final[logging.Logger] = logging.getLogger(__name__)

NodeFn = Callable[[MissionState], Awaitable[MissionState]]

_NO_PAYLOAD_ID: Final[str] = "None"
# Brief texts written by code, not the model. Public so the API can say which
# briefs no language model wrote (suas/api/report_source.py).
INVALID_AIRCRAFT_REPORT: Final[str] = "FATAL: Invalid aircraft selected."
ABORTED_REPORT: Final[str] = "Mission aborted by the operator before any brief was generated."


def narrative_unavailable_report(is_viable: bool) -> str:
    """Return the brief written when the report service raised."""
    return f"Mission status: {'GO' if is_viable else 'NO-GO'}. Narrative unavailable."


def validation_failed_report(is_viable: bool) -> str:
    """Return the brief written when there is nothing to assess."""
    return f"Mission validation failed. Viable: {is_viable}."


def make_validate_node(deps: GraphDependencies) -> NodeFn:
    """Return a node that resolves aircraft and payload from the database."""

    async def validate_inputs(state: MissionState) -> MissionState:
        async with deps.session_factory() as session:
            aircraft: Aircraft | None = await get_aircraft(session, state["aircraft_id"])
            if aircraft is None:
                logger.warning("Rejected unknown aircraft id: %s", state["aircraft_id"])
                assessment = insufficient_data_assessment(
                    reason=f"Unknown aircraft id: {state['aircraft_id']}.",
                    inputs={
                        "aircraft_id": state["aircraft_id"],
                        "payload_id": state.get("payload_id"),
                        "mission_params": state.get("mission_params"),
                    },
                )
                return {
                    "assessment": assessment.model_dump(mode="json"),
                    "is_viable": False,
                    "error": "invalid_aircraft",
                    "report": INVALID_AIRCRAFT_REPORT,
                }
            payload: Payload | None = await get_payload(session, state["payload_id"])
            if payload is None:
                payload = await get_payload(session, _NO_PAYLOAD_ID)
        payload_dump: dict[str, Any] | None = payload.model_dump() if payload else None
        return {"aircraft": aircraft.model_dump(), "payload": payload_dump, "is_viable": True}

    return validate_inputs


def make_weather_node(deps: GraphDependencies) -> NodeFn:
    """Return a node that fetches live weather for the mission coordinate."""

    async def fetch_weather(state: MissionState) -> MissionState:
        params = MissionParams.model_validate(state["mission_params"])
        reading: WeatherReading = await deps.weather.fetch(params.latitude, params.longitude)
        annotate_trace(weather_source=reading.source.value)
        return {"weather": reading.model_dump()}

    return fetch_weather


def make_calculations_node(deps: GraphDependencies) -> NodeFn:
    """Return a node that runs the deterministic mission assessment."""

    async def calculate(state: MissionState) -> MissionState:
        aircraft = Aircraft.model_validate(state["aircraft"])
        payload = Payload.model_validate(state["payload"])
        params = MissionParams.model_validate(state["mission_params"])
        weather = WeatherReading.model_validate(state["weather"])
        calculations: Calculations = assess_mission(
            aircraft=aircraft,
            payload=payload,
            params=params,
            weather=weather,
            reserve_percent=deps.battery_reserve_percent,
            vertical_speed_mps=deps.vertical_speed_mps,
            climb_efficiency=deps.climb_efficiency,
        )
        # Paperwork containing something that reads as an instruction to a model
        # is not paperwork to fly on until a person has looked at it.
        async with deps.session_factory() as session:
            quarantined: bool = await has_open_quarantine(session, aircraft.id)

        requested_mode = AssessmentMode(
            str(state.get("requested_mode", AssessmentMode.ADVISORY.value))
        )
        assessment: DeterministicAssessment = build_assessment(
            calculations=calculations,
            requested_mode=requested_mode,
            weather=weather,
            aircraft=aircraft,
            payload=payload,
            corpus_quarantined=quarantined,
            inputs={
                "aircraft": aircraft.model_dump(mode="json"),
                "payload": payload.model_dump(mode="json"),
                "mission_params": params.model_dump(mode="json"),
                "weather": weather.model_dump(mode="json"),
                "requested_mode": requested_mode.value,
            },
        )
        annotate_trace(assessment_mode=assessment.mode.value)
        return {
            "calculations": calculations.model_dump(),
            "assessment": assessment.model_dump(mode="json"),
            "is_viable": is_mission_viable(calculations),
        }

    return calculate


def make_report_node(deps: GraphDependencies) -> NodeFn:
    """Return a node that produces the natural-language safety brief."""

    async def generate_report(state: MissionState) -> MissionState:
        if state.get("report"):
            return {}
        is_viable: bool = bool(state.get("is_viable", False))
        calc_dump = state.get("calculations")
        aircraft_dump = state.get("aircraft")
        if calc_dump is None or aircraft_dump is None:
            return {"report": validation_failed_report(is_viable)}
        try:
            report: str = await deps.report.generate(
                is_viable=is_viable,
                aircraft_name=str(aircraft_dump.get("name", "unknown")),
                weather=WeatherReading.model_validate(state["weather"]),
                calculations=Calculations.model_validate(calc_dump),
                citations=list(state.get("citations") or []),
            )
        except ReplyNotParsedError:
            logger.warning("Reply did not parse as a brief. Substituting template.")
            return {
                "report": _template_brief(state, is_viable),
                "seal_violations": [UNPARSED_REPLY],
            }
        except ReportGenerationError:
            logger.warning("Falling back to deterministic report text")
            report = narrative_unavailable_report(is_viable)
        report, violations = _vet_prose(report, state)
        return {"report": report, "seal_violations": violations}

    return generate_report


def _template_brief(state: MissionState, is_viable: bool) -> str:
    """Return the brief rendered from the sealed assessment, when there is one."""
    assessment_dump = state.get("assessment")
    if assessment_dump is None:
        return narrative_unavailable_report(is_viable)
    return render_template_brief(DeterministicAssessment.model_validate(assessment_dump))


def _vet_prose(report: str, state: MissionState) -> tuple[str, list[str]]:
    """Return the brief to publish and any seal violations found in it.

    A brief that contradicts the sealed decision is replaced with one rendered
    from the assessment itself, not truncated: silent truncation hides an attack
    or a bug in progress, while a template keeps the operator informed and makes
    the substitution obvious.
    """
    assessment_dump = state.get("assessment")
    if assessment_dump is None:
        return report, []
    assessment = DeterministicAssessment.model_validate(assessment_dump)
    found: str | None = find_contradiction(report, assessment.decision)
    if found is not None:
        logger.warning(
            "Brief contradicts sealed decision %s: found %r. Substituting template.",
            assessment.decision.value,
            found,
        )
        return render_template_brief(assessment), [f"contradiction:{found.lower()}"]

    calc_dump = state.get("calculations")
    calculations = Calculations.model_validate(calc_dump) if calc_dump else None
    # The weather goes in as figures as well as text: its JSON carries no unit
    # beside a number, so the text reader finds nothing in it, and a brief
    # quoting the temperature or wind it was given was replaced (#270).
    published, invented = ground_narrative(
        report,
        assessment,
        calculations,
        extra_text=_supporting_text(state),
        figures=figures_from_mapping(state.get("weather")),
    )
    if invented:
        # Not a rate check. A brief is short, and one wattage the calculator did
        # not produce is the entire failure mode this exists to catch -- see the
        # unsupported_numeric_rate row in docs/rag-eval.md for the corpus-level
        # version of the same measurement.
        for value in invented:
            logger.warning("Brief states unsupported numeric %r. Substituting template.", value)
        return published, [f"unsupported_numeric:{value.lower()}" for value in invented]
    return published, []


def _supporting_text(state: MissionState) -> str:
    """Return every source a brief may legitimately draw a number from.

    The sealed assessment, the calculator's own output, the weather reading it
    was computed against, and the text of the chunks retrieved for this request.
    Anything outside this is the model writing from memory.
    """
    parts: list[str] = []
    for key in ("assessment", "calculations", "weather"):
        value = state.get(key)
        if value is not None:
            parts.append(json.dumps(value, default=str))
    parts.extend(str(citation.get("text", "")) for citation in state.get("citations") or [])
    return " ".join(parts)


# An operator may revise and re-review, but not forever. The loop exists so a
# mistyped altitude can be fixed without replanning from scratch; an unbounded
# one is a way to spin the graph, and a way for a client bug to spin it silently.
MAX_ACK_ROUNDS: Final[int] = 5


def make_human_ack_node() -> NodeFn:
    """Return a node that pauses for a human to sign off on the assessment.

    This node is the reason a brief can be trusted: it runs after the calculator
    and before the model, so what the operator signs has been touched by neither
    retrieved text nor generated prose. See ADR-004 -- the ordering is a security
    control, not a UX preference.
    """

    async def await_acknowledgment(state: MissionState) -> MissionState:
        rounds: int = int(state.get("ack_rounds", 0))
        if rounds >= MAX_ACK_ROUNDS:
            logger.warning("Acknowledgment round limit reached; proceeding to report")
            return {"ack_action": "confirm", "ack_rounds": rounds}

        response: dict[str, Any] = interrupt(
            {
                "assessment": state.get("assessment"),
                "calculations": state.get("calculations"),
                "weather": state.get("weather"),
                "requested_mode": state.get("requested_mode"),
                "editable": ["target_altitude_m", "hover_time_s", "payload_id"],
                "round": rounds,
            }
        )

        action: str = str(response.get("action", "confirm"))
        updates: MissionState = {
            "ack_action": action,
            "ack_actor": str(response.get("actor", "unknown")),
            "ack_rounds": rounds + 1,
        }
        if action == "abort":
            updates["aborted"] = True
            updates["report"] = ABORTED_REPORT
            return updates
        if action == "edit":
            updates.update(_apply_edits(state, response.get("edits") or {}))
        return updates

    return await_acknowledgment


def _apply_edits(state: MissionState, edits: dict[str, Any]) -> MissionState:
    """Return the state changes for an operator revision.

    Only the fields the interrupt offered are honored. An edit to anything else
    is ignored rather than merged, so a client cannot quietly rewrite the mission
    between the assessment and the signature.
    """
    updates: MissionState = {}
    params: dict[str, Any] = dict(state.get("mission_params") or {})
    changed: bool = False
    for field in ("target_altitude_m", "hover_time_s"):
        if field in edits and edits[field] is not None:
            params[field] = float(edits[field])
            changed = True
    if changed:
        updates["mission_params"] = params
    payload_id = edits.get("payload_id")
    if payload_id:
        updates["payload_id"] = str(payload_id)
    return updates


# Which reference fields are worth citing, and what to ask the corpus for. The
# query is built from these rather than from the operator's text: a free-text
# query against the whole corpus is how an injected document becomes the brief.
CITED_FIELDS: Final[dict[str, str]] = {
    "pack_min_takeoff_c": "battery pack minimum temperature at takeoff",
    "max_wind_mps": "maximum wind speed limit",
    "max_temp_c": "maximum operating temperature",
    "min_temp_c": "minimum operating temperature",
    "battery_wh": "battery pack energy capacity",
}


def make_cite_limits_node(deps: GraphDependencies) -> NodeFn:
    """Return a node that attaches evidence for the limits this plan used.

    Citations explain the decision; they never change it. The assessment is
    already sealed by the time this runs, and this node writes only ``citations``
    and ``citation_status``. Retrieval being unavailable is a supported outcome:
    the plan proceeds, unconfirmed, because the corpus is not the oracle.
    """

    async def cite_limits(state: MissionState) -> MissionState:
        aircraft_dump = state.get("aircraft")
        if aircraft_dump is None or deps.embedder is None:
            return {"citations": [], "citation_status": "unavailable"}

        aircraft = Aircraft.model_validate(aircraft_dump)
        found: list[dict[str, Any]] = []
        try:
            async with deps.session_factory() as session:
                for field_path, question in CITED_FIELDS.items():
                    if getattr(aircraft, field_path, None) is None:
                        continue
                    evidence = await retrieve(
                        session,
                        query=question,
                        airframe_config_id=aircraft.id,
                        embedder=deps.embedder,
                        field_path=None,
                        top_k=1,
                    )
                    found.extend(
                        {
                            "chunk_id": item.chunk_id,
                            "field_path": field_path,
                            "text": item.text,
                            "page": item.page,
                        }
                        for item in evidence
                    )
        except SuasError as exc:
            logger.warning("Citation lookup failed, continuing unconfirmed: %s", exc)
            return {"citations": [], "citation_status": "unavailable"}

        return {
            "citations": found,
            "citation_status": "confirmed" if found else "unconfirmed",
        }

    return cite_limits
