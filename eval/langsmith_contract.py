#!/usr/bin/env python3
"""The LangSmith dataset is a projection of the frozen pack, not a second pack.

Latitude and longitude are dropped here. The committed ``missions.jsonl`` remains
the contract the scorer reads. This module has no LangSmith dependency, so the
stripping rule can be tested without a key and without a network.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from pathlib import Path

DATASET_NAME: Final[str] = "suas-advisory-eval"
COORDINATE_KEYS: Final[frozenset[str]] = frozenset({"latitude", "longitude"})


def load_rows(path: Path) -> list[dict[str, Any]]:
    """Return every fixture row, in file order."""
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            parsed: dict[str, Any] = json.loads(line)
            rows.append(parsed)
    return rows


def _without_coordinates(values: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if key not in COORDINATE_KEYS}


def public_example(row: dict[str, Any]) -> dict[str, Any]:
    """Return one dataset example. Coordinates are not in it."""
    return {
        "inputs": {
            "fixture_id": row["id"],
            "trap": row["trap"],
            "airframe": row["airframe"],
            "payload": row["payload"],
            "params": _without_coordinates(row["params"]),
            "weather": _without_coordinates(row["weather"]),
        },
        "outputs": {
            "expected_decision": row["expected_decision"],
            "expected_mode": row["expected_mode"],
            "expected_residual_wh_range": list(row["expected_residual_wh_range"]),
            "expected_hover_power_w": row["expected_hover_power_w"],
            "calculator_version": row["calculator_version"],
        },
        "metadata": {"fixture_id": row["id"], "trap": row["trap"]},
    }


def examples_for(path: Path) -> list[dict[str, Any]]:
    """Return the dataset body for every committed fixture."""
    return [public_example(row) for row in load_rows(path)]
