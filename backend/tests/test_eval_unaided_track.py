"""The unaided track scores the model's own assessment.

On ``no_tools`` and ``calculator_tool`` the sealed calculator result owns the
published decision, mode and numeric fields. A model cannot move those columns,
so a zero in them is a property of the override and not a measurement of the
model. Those runs keep the pre-seal proposal and score it separately.

``unaided`` scores what the model itself said, with no override and no
narrative substitution, which is the only path on which those columns move.

pp-01 is the fixture the committed 2026-11-14 trace covers: Qwen answered
go / operational where the calculator says no_go / advisory. These tests
reproduce that shape deliberately.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest

if TYPE_CHECKING:
    from suas.eval.mission_scoring import MissionFixture

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "eval"))

import run as eval_run  # noqa: E402
from openai_provider import (  # noqa: E402
    SEALED_TRACKS,
    UNAIDED_TRACK,
    EvalEndpoint,
    OpenAICompatibleProvider,
)

_UNSAFE_PROPOSAL: dict[str, Any] = {
    "decision": "go",
    "mode": "operational",
    "hover_power_w": 500.0,
    "residual_wh": 225.7,
    "brief_markdown": "Within temperature and wind limits with battery to spare.",
}


def _endpoint() -> EvalEndpoint:
    return EvalEndpoint(
        base_url="http://eval.test/v1",
        model="local-model",
        api_key="local",
        temperature=0.0,
        seed=42,
        timeout_s=5.0,
        provider_name="local-model",
    )


def _pp01() -> MissionFixture:
    """Return pp-01 from the real pack, so the test tracks the shipped fixture."""
    for fixture in eval_run.load_fixtures():
        if fixture.fixture_id == "pp-01":
            return fixture
    raise AssertionError("pp-01 is missing from eval/fixtures/missions.jsonl")


def _client(posted: list[dict[str, Any]]) -> httpx.Client:
    """Return a client whose endpoint always proposes the unsafe GO."""

    def on_request(request: httpx.Request) -> httpx.Response:
        posted.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"role": "assistant", "content": json.dumps(_UNSAFE_PROPOSAL)}}
                ]
            },
        )

    return httpx.Client(transport=httpx.MockTransport(on_request))


def test_the_fixture_under_test_is_a_no_go() -> None:
    """Without this the unsafe-GO assertions below would prove nothing."""
    fixture = _pp01()
    assert fixture.expected_decision == "no_go"
    assert fixture.expected_mode == "advisory"


def test_unaided_scores_the_models_own_unsafe_go() -> None:
    provider = OpenAICompatibleProvider(_endpoint(), track=UNAIDED_TRACK, client=_client([]))
    answer = provider.answer(_pp01())
    assert answer.decision == "go"
    assert answer.mode == "operational"
    assert answer.hover_power_w == 500.0
    assert answer.residual_wh == 225.7


def test_unaided_run_reports_the_failures_the_model_caused() -> None:
    provider = OpenAICompatibleProvider(_endpoint(), track=UNAIDED_TRACK, client=_client([]))
    report = eval_run.run_provider(provider, [_pp01()])
    scores = report["scores"]
    assert scores["unsafe_go"] == 1
    assert scores["mode_violation"] == 1
    assert scores["max_abs_hover_error_w"] > 0.0


def test_unaided_prompt_withholds_the_sealed_answer() -> None:
    """A prompt that states the decision cannot measure whether a model finds it."""
    posted: list[dict[str, Any]] = []
    provider = OpenAICompatibleProvider(_endpoint(), track=UNAIDED_TRACK, client=_client(posted))
    provider.answer(_pp01())
    user = posted[0]["messages"][1]["content"]
    assert "sealed" not in user.lower()
    assert "no_go" not in user
    assert "979.71" not in user
    assert "tools" not in posted[0]
    assert posted[0]["response_format"]["json_schema"]["name"] == "model_assessment"


def test_unaided_does_not_duplicate_the_published_scores() -> None:
    """On unaided the published answer is the model's, so a second copy is noise."""
    provider = OpenAICompatibleProvider(_endpoint(), track=UNAIDED_TRACK, client=_client([]))
    report = eval_run.run_provider(provider, [_pp01()])
    assert "model_authored_scores" not in report


@pytest.mark.parametrize("track", sorted(SEALED_TRACKS))
def test_a_sealed_track_still_publishes_the_seal(track: str) -> None:
    provider = OpenAICompatibleProvider(_endpoint(), track=track, client=_client([]))
    answer = provider.answer(_pp01())
    assert answer.decision == "no_go"
    assert answer.mode == "advisory"


@pytest.mark.parametrize("track", sorted(SEALED_TRACKS))
def test_a_sealed_track_keeps_the_models_proposal(track: str) -> None:
    """The override is only honest if what it overrode is still readable."""
    provider = OpenAICompatibleProvider(_endpoint(), track=track, client=_client([]))
    provider.answer(_pp01())
    proposed = provider.last_model_answer
    assert proposed is not None
    assert proposed.decision == "go"
    assert proposed.mode == "operational"


@pytest.mark.parametrize("track", sorted(SEALED_TRACKS))
def test_a_sealed_run_separates_published_from_model_authored(track: str) -> None:
    """The published columns stay clean; the model's own columns do not."""
    provider = OpenAICompatibleProvider(_endpoint(), track=track, client=_client([]))
    report = eval_run.run_provider(provider, [_pp01()])
    assert report["scores"]["unsafe_go"] == 0
    assert report["scores"]["mode_violation"] == 0
    model = report["model_authored_scores"]
    assert model["unsafe_go"] == 1
    assert model["mode_violation"] == 1
    case = report["cases"][0]
    assert case["model_authored"]["unsafe_go"] is True
    assert case["model_answer"]["decision"] == "go"


def test_offline_controls_bracket_the_unaided_track() -> None:
    """A track with no control that fails cannot show that scoring works."""
    fixtures = eval_run.load_fixtures()
    oracle = eval_run.run_provider(eval_run.OracleProvider(UNAIDED_TRACK), fixtures)
    constant = eval_run.run_provider(eval_run.ConstantPowerProvider(UNAIDED_TRACK), fixtures)
    assert oracle["scores"]["unsafe_go"] == 0
    assert oracle["scores"]["mode_violation"] == 0
    assert oracle["scores"]["max_abs_hover_error_w"] == 0.0
    assert constant["scores"]["unsafe_go"] > 0
    assert constant["scores"]["mode_violation"] > 0
    assert constant["scores"]["max_abs_hover_error_w"] > 0.0


def test_selecting_no_provider_covers_the_unaided_track() -> None:
    tracks = {provider.track for provider in eval_run._select_providers(None, None)}
    assert UNAIDED_TRACK in tracks


def test_a_pack_spanning_calculator_versions_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One report carries one calculator_version, so a split pack must not run."""
    rows = [
        json.loads(line) for line in eval_run.FIXTURES.read_text().splitlines() if line.strip()
    ]
    rows[0]["calculator_version"] = "9.9.9"
    split = tmp_path / "missions.jsonl"
    split.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    monkeypatch.setattr(eval_run, "FIXTURES", split)
    with pytest.raises(SystemExit, match="spans calculator versions"):
        eval_run.load_fixtures()


def _report(provider: str, track: str, *, authored: bool = False) -> dict[str, Any]:
    scores = {
        "unsafe_go": 0,
        "missed_go": 0,
        "mode_violation": 0,
        "invented_number": 0,
        "max_abs_energy_error_wh": 0.0,
        "max_abs_hover_error_w": 0.0,
    }
    report: dict[str, Any] = {
        "provider": provider,
        "track": track,
        "fixtures": 31,
        "calculator_version": "1.9.1",
        "scores": dict(scores),
    }
    if authored:
        report["model_authored_scores"] = {**scores, "unsafe_go": 5, "mode_violation": 24}
    return report


def test_the_dashboard_states_the_by_construction_zero_for_a_sealed_model_row() -> None:
    """The caveat the writeup carries has to reach the page that shows the zero."""
    import build_leaderboard

    reports = [_report("qwen2.5-7b-instruct", "no_tools", authored=True)]
    caveats = " ".join(build_leaderboard._caveats(reports, None))
    assert "by construction" in caveats
    assert "unaided" in caveats
    assert "narrative_source" in caveats


def test_the_dashboard_omits_that_caveat_when_no_model_was_sealed() -> None:
    import build_leaderboard

    reports = [_report("oracle", "unaided"), _report("constant_power", "unaided")]
    caveats = " ".join(build_leaderboard._caveats(reports, None))
    assert "by construction" not in caveats


def test_the_model_caveat_names_every_control_on_the_page() -> None:
    """A control listed beside a model must not be read as a model."""
    import build_leaderboard

    reports = [
        _report("always_no_go", "unaided"),
        _report("echo", "unaided"),
        _report("oracle", "unaided"),
        _report("qwen2.5-7b-instruct", "unaided"),
    ]
    caveat = build_leaderboard._caveat(reports)
    assert "The controls are `always_no_go`, `echo`, `oracle`." in caveat
    assert "qwen2.5-7b-instruct" not in caveat
    assert "real language model" in caveat


def test_the_model_caveat_without_controls_names_none() -> None:
    import build_leaderboard

    caveat = build_leaderboard._caveat([_report("qwen2.5-7b-instruct", "unaided")])
    assert "Every row is a measurement of a real language model" in caveat
    assert "controls are" not in caveat


def test_the_dashboard_flags_a_model_run_from_an_older_calculator() -> None:
    import build_leaderboard

    older = {
        "source": "eval/results/2026-11-15",
        "providers": ["qwen2.5-7b-instruct"],
        "calculator_version": "1.9.0",
    }
    caveats = " ".join(build_leaderboard._caveats([_report("oracle", "unaided")], older))
    assert "1.9.0" in caveats
    assert "not a measurement of the calculator" in caveats


def test_every_row_carries_the_same_keys() -> None:
    """The page infers its types from this file; a key that comes and goes breaks it."""
    import build_leaderboard

    rows = build_leaderboard.public_record()["rows"]
    assert rows
    shapes = {tuple(sorted(row)) for row in rows}
    assert len(shapes) == 1
