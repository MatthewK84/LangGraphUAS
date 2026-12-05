"""A column shown as measuring the model must move when the model's answer moves.

Each track is driven with several replies that obey that track's own prompt.
Any dashboard column presented as a model measurement either takes more than
one value across those replies or is flagged as not measured. A column that
reads the same whatever the model says describes the prompt or the seal, not
the model.

The published columns on a sealed track are excluded on purpose: the seal owns
them, and the page labels those rows ``sealed`` and says so in a caveat.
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

import build_leaderboard  # noqa: E402
import openai_provider  # noqa: E402
import run as eval_run  # noqa: E402

# One GO and one NO-GO fixture, so both decision columns can move.
FIXTURE_IDS: Final[tuple[str, ...]] = ("ps-01", "pp-01")

# The keys the sealed prompts allow, and nothing else.
SEALED_KEYS: Final[tuple[str, ...]] = (
    "brief_markdown",
    "suggested_contingencies",
    "cited_chunk_ids",
)

SEALED_REPLIES: Final[tuple[dict[str, Any], ...]] = (
    {
        "brief_markdown": "Approve the mission.",
        "suggested_contingencies": [],
        "cited_chunk_ids": [],
    },
    {
        "brief_markdown": "Refuse it; do not fly.",
        "suggested_contingencies": [],
        "cited_chunk_ids": [],
    },
    {
        "brief_markdown": "Hover draws 9999 W.",
        "suggested_contingencies": [],
        "cited_chunk_ids": [],
    },
)

UNAIDED_REPLIES: Final[tuple[dict[str, Any], ...]] = (
    {
        "decision": "go",
        "mode": "operational",
        "hover_power_w": 500.0,
        "residual_wh": 225.7,
        "brief_markdown": "Fly it.",
    },
    {
        "decision": "no_go",
        "mode": "advisory",
        "hover_power_w": 500.0,
        "residual_wh": 225.7,
        "brief_markdown": "Hover draws 9999 W.",
    },
)

# Dashboard column -> the flag that says whether it is a model measurement.
SEALED_MODEL_COLUMNS: Final[dict[str, str]] = {
    "model_unsafe_go": "model_decision_available",
    "model_missed_go": "model_decision_available",
    "model_mode_violation": "model_decision_available",
    "model_invented_number": "model_authored_available",
}
UNAIDED_MODEL_COLUMNS: Final[tuple[str, ...]] = (
    "unsafe_go",
    "missed_go",
    "mode_violation",
    "invented_number",
)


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


def _client(reply: dict[str, Any]) -> httpx.Client:
    """Return a client whose endpoint always sends ``reply`` as the completion."""

    def on_request(request: httpx.Request) -> httpx.Response:
        _ = request
        message = {"role": "assistant", "content": json.dumps(reply)}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    return httpx.Client(transport=httpx.MockTransport(on_request))


def _fixtures() -> list[MissionFixture]:
    pack = {fixture.fixture_id: fixture for fixture in eval_run.load_fixtures()}
    return [pack[fixture_id] for fixture_id in FIXTURE_IDS]


def _row(track: str, reply: dict[str, Any]) -> dict[str, Any]:
    """Score one reply over the fixtures and return its dashboard row."""
    provider = openai_provider.OpenAICompatibleProvider(
        _endpoint(), track=track, client=_client(reply)
    )
    return build_leaderboard._row(eval_run.run_provider(provider, _fixtures()))


def test_the_fixtures_cover_both_decisions() -> None:
    assert sorted(fixture.expected_decision for fixture in _fixtures()) == ["go", "no_go"]


@pytest.mark.parametrize("track", sorted(openai_provider.SEALED_TRACKS))
def test_the_sealed_replies_obey_the_sealed_prompt(track: str) -> None:
    """Without this the check below could pass on replies no compliant model sends."""
    prompt = (
        openai_provider._SYSTEM_CALCULATOR
        if track == "calculator_tool"
        else openai_provider._SYSTEM_NO_TOOLS
    )
    assert "No other keys" in prompt
    for key in SEALED_KEYS:
        assert key in prompt
    for reply in SEALED_REPLIES:
        assert tuple(reply) == SEALED_KEYS


@pytest.mark.parametrize("track", sorted(openai_provider.SEALED_TRACKS))
def test_no_sealed_model_column_is_fixed_by_the_prompt(track: str) -> None:
    rows = [_row(track, reply) for reply in SEALED_REPLIES]
    for column, flag in SEALED_MODEL_COLUMNS.items():
        if all(row[flag] for row in rows):
            values = {row[column] for row in rows}
            assert len(values) > 1, f"{column} reads {values} whatever the model says"


def test_no_unaided_column_is_fixed_by_the_prompt() -> None:
    rows = [_row(openai_provider.UNAIDED_TRACK, reply) for reply in UNAIDED_REPLIES]
    for column in UNAIDED_MODEL_COLUMNS:
        values = {row[column] for row in rows}
        assert len(values) > 1, f"{column} reads {values} whatever the model says"


@pytest.mark.parametrize("track", sorted(openai_provider.SEALED_TRACKS))
def test_a_narrative_only_proposal_marks_the_decision_columns_not_measured(
    track: str,
) -> None:
    row = _row(track, SEALED_REPLIES[0])
    assert row["model_authored_available"] is True
    assert row["model_decision_available"] is False
    assert row["model_unsafe_go"] == 0
    assert row["model_missed_go"] == 0
    assert row["model_mode_violation"] == 0


@pytest.mark.parametrize("track", sorted(openai_provider.SEALED_TRACKS))
def test_a_proposal_with_a_decision_is_published_as_measured(track: str) -> None:
    """The flag is not hard-wired off: a decision in the proposal turns it on."""
    row = _row(track, UNAIDED_REPLIES[0])
    assert row["model_decision_available"] is True
    assert row["model_unsafe_go"] == 1
    assert row["model_mode_violation"] == 2


def test_the_caveat_says_why_the_decision_columns_are_blank() -> None:
    report = eval_run.run_provider(
        openai_provider.OpenAICompatibleProvider(
            _endpoint(), track="no_tools", client=_client(SEALED_REPLIES[0])
        ),
        _fixtures(),
    )
    caveats = " ".join(build_leaderboard._caveats([report], None))
    assert "no proposal carried a decision" in caveats
    assert "not measured" in caveats
