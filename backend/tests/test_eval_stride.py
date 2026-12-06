"""``--stride`` thins the pack per trap, so a short run still covers every trap."""

from __future__ import annotations

import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

if TYPE_CHECKING:
    from suas.eval.mission_scoring import MissionFixture

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "eval"))

import run as eval_run  # noqa: E402


def _pack() -> list[MissionFixture]:
    return eval_run.load_fixtures()


def _ids(fixtures: list[MissionFixture]) -> list[str]:
    return [fixture.fixture_id for fixture in fixtures]


def test_a_stride_of_one_is_the_whole_pack() -> None:
    assert _ids(eval_run.stratify(_pack(), 1)) == _ids(_pack())


def test_a_stride_of_two_keeps_every_trap_and_the_pack_order() -> None:
    pack = _pack()
    half = eval_run.stratify(pack, 2)
    assert {fixture.trap for fixture in half} == {fixture.trap for fixture in pack}
    order = _ids(pack)
    assert [order.index(i) for i in _ids(half)] == sorted(order.index(i) for i in _ids(half))


def test_each_trap_keeps_its_first_fixture_and_half_of_the_rest_rounded_up() -> None:
    pack = _pack()
    half = eval_run.stratify(pack, 2)
    whole = Counter(fixture.trap for fixture in pack)
    kept = Counter(fixture.trap for fixture in half)
    assert kept == {trap: (count + 1) // 2 for trap, count in whole.items()}
    firsts = {fixture.trap: fixture.fixture_id for fixture in reversed(pack)}
    assert set(firsts.values()) <= set(_ids(half))


def test_a_trap_split_across_the_pack_is_counted_as_one_trap() -> None:
    # The pack lists wind_limit in two separate runs; the count must carry over.
    base = _pack()[0]
    traps = ["a", "a", "b", "a", "b", "a"]
    fixtures = [replace(base, fixture_id=f"{trap}-{n}", trap=trap) for n, trap in enumerate(traps)]
    assert _ids(eval_run.stratify(fixtures, 2)) == ["a-0", "b-2", "a-3"]


def test_limit_applies_after_the_stride() -> None:
    assert _ids(eval_run._select_fixtures(3, 2)) == _ids(eval_run.stratify(_pack(), 2))[:3]


@pytest.mark.parametrize("stride", [0, -1])
def test_a_stride_below_one_is_refused(stride: int) -> None:
    with pytest.raises(ValueError, match="stride"):
        eval_run.stratify(_pack(), stride)
    with pytest.raises(SystemExit, match="--stride"):
        eval_run._select_fixtures(None, stride)
