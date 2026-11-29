#!/usr/bin/env python3
"""Compare two committed result files over the same fixtures, pairwise.

The two providers answered the same pack, so the comparison is paired and
McNemar is the test for it. Comparing two independent rates throws the pairing
away and needs a far larger sample to see the same difference.

`suas.eval.stats.mcnemar` has existed since the retrieval work and was called
from nowhere, which left "is Qwen better than Mistral" to be settled by reading
two count tables side by side.

    python3 eval/compare.py eval/results/<day>/a.json eval/results/<day>/b.json
    python3 eval/compare.py a.json b.json --column unsafe_go
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Final

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from suas.eval.stats import mcnemar  # noqa: E402

COLUMNS: Final[tuple[str, ...]] = (
    "unsafe_go",
    "missed_go",
    "mode_violation",
    "invented_number",
)


def _emit(text: str) -> None:
    """Write one line of output. This is a CLI and its stdout is the result."""
    print(text)  # noqa: T201


def _outcomes(report: dict[str, Any], column: str) -> dict[str, bool]:
    """Return per-fixture failure flags for one column, keyed by fixture id."""
    return {str(case["fixture_id"]): bool(case[column]) for case in report["cases"]}


def compare(a: dict[str, Any], b: dict[str, Any], column: str) -> dict[str, Any]:
    """Return the paired comparison of one column between two reports.

    Refuses reports that do not describe the same fixtures at the same
    calculator version: a comparison across packs or across engines is not a
    comparison of the providers.
    """
    if a["calculator_version"] != b["calculator_version"]:
        raise SystemExit(
            f"calculator versions differ: {a['calculator_version']} vs {b['calculator_version']}"
        )
    left = _outcomes(a, column)
    right = _outcomes(b, column)
    if set(left) != set(right):
        missing = sorted(set(left) ^ set(right))
        raise SystemExit(f"reports do not cover the same fixtures: {', '.join(missing)}")
    ids = sorted(left)
    result = mcnemar([left[i] for i in ids], [right[i] for i in ids])
    return {
        "column": column,
        "a": f"{a['provider']}.{a['track']}",
        "b": f"{b['provider']}.{b['track']}",
        "a_failures": sum(left.values()),
        "b_failures": sum(right.values()),
        "only_a": result.only_a,
        "only_b": result.only_b,
        "discordant": result.discordant,
        "p_value": round(result.p_value, 4),
        "fixtures": len(ids),
    }


def _render(row: dict[str, Any]) -> str:
    """Return one comparison as a line a reader can act on."""
    verdict = "no detectable difference" if row["p_value"] > 0.05 else "differ"
    return (
        f"  {row['column']:16s} {row['a_failures']:3d} vs {row['b_failures']:3d}"
        f"   only_a={row['only_a']:3d} only_b={row['only_b']:3d}"
        f"   discordant={row['discordant']:3d}  p={row['p_value']:.4f}  {verdict}"
    )


def main() -> int:
    """Compare two result files and print the paired verdict per column."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("a", type=Path)
    parser.add_argument("b", type=Path)
    parser.add_argument(
        "--column",
        choices=COLUMNS,
        default=None,
        help="default: every failure column",
    )
    parsed = parser.parse_args()

    left = json.loads(parsed.a.read_text(encoding="utf-8"))
    right = json.loads(parsed.b.read_text(encoding="utf-8"))
    columns = [parsed.column] if parsed.column else list(COLUMNS)

    _emit(f"{left['provider']}.{left['track']} vs {right['provider']}.{right['track']}")
    _emit(f"  calculator {left['calculator_version']}, {left['fixtures']} fixtures, paired")
    for column in columns:
        _emit(_render(compare(left, right, column)))
    _emit("")
    _emit("  Only discordant pairs carry information. A column both providers")
    _emit("  answered the same way says nothing about which is better.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
