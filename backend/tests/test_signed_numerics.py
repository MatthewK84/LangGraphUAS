"""A minus sign is part of the number the seal checks.

The number pattern used to start at the first digit, so "-20 C" was read as
"20 C". A narrative quoting a -20 C pack floor was then checked against +20 C:
it was rejected when the figure was right, and passed when a +20 C figure
happened to exist. These tests pin the sign on both the unit-aware path and the
unit-blind one, and that a hyphen used as punctuation is still not a sign.
"""

import pytest

from suas.api.narrative import ungrounded_from_violations
from suas.graph.seal import GroundedFigure, figures_from_text, unsupported_numerics

MINUS = "\u2212"


@pytest.mark.parametrize(
    ("prose", "figure", "expected"),
    [
        ("The pack floor is -20 C.", GroundedFigure(-20.0, "C"), []),
        ("The pack floor is -20 C.", GroundedFigure(20.0, "C"), ["-20 C"]),
        ("The pack floor is 20 C.", GroundedFigure(-20.0, "C"), ["20 C"]),
        ("Residual (-12.5 Wh) is short.", GroundedFigure(-12.46, "Wh"), []),
        (f"Residual is {MINUS}12.5 Wh.", GroundedFigure(-12.5, "Wh"), []),
        (f"Residual is {MINUS}12.5 Wh.", GroundedFigure(12.5, "Wh"), ["-12.5 Wh"]),
    ],
)
def test_a_signed_figure_matches_only_a_figure_of_the_same_sign(
    prose: str, figure: GroundedFigure, expected: list[str]
) -> None:
    assert unsupported_numerics(prose, "", figures=[figure]) == expected


@pytest.mark.parametrize(
    "prose",
    ["Draw is 10-20 W.", "A pre-20 W draw.", "Draw - 20 W.", "Draw is 10" + MINUS + "20 W."],
)
def test_a_hyphen_used_as_punctuation_is_not_a_sign(prose: str) -> None:
    assert unsupported_numerics(prose, "", figures=[GroundedFigure(20.0, "W")]) == []
    assert unsupported_numerics(prose, "", figures=[GroundedFigure(-20.0, "W")]) == ["20 W"]


@pytest.mark.parametrize(
    ("prose", "supporting", "expected"),
    [
        ("Floor is -20 C.", "pack floor -20", []),
        ("Floor is 20 C.", "pack floor -20", ["20 C"]),
        ("Floor is -20 C.", "pack floor 20", ["-20 C"]),
        (f"Floor is {MINUS}20 C.", "pack floor -20", []),
        ("Draw is 20 W.", "draw 10-20", []),
    ],
)
def test_the_unit_blind_path_reads_the_sign_too(
    prose: str, supporting: str, expected: list[str]
) -> None:
    assert unsupported_numerics(prose, supporting) == expected


def test_supporting_text_figures_keep_their_sign() -> None:
    found = figures_from_text(f"Floor {MINUS}5 C, ceiling 45 C, range 10-20 W.")
    assert found == [
        GroundedFigure(-5.0, "C"),
        GroundedFigure(45.0, "C"),
        GroundedFigure(20.0, "W"),
    ]


def test_a_withheld_negative_figure_reaches_the_api_with_its_sign() -> None:
    flagged = unsupported_numerics(f"Residual {MINUS}7 Wh.", "", figures=[])
    assert flagged == ["-7 Wh"]
    parsed = ungrounded_from_violations([f"unsupported_numeric:{flagged[0]}"])
    assert [(item.value, item.unit) for item in parsed] == [("-7", "Wh")]
