#!/usr/bin/env python3
"""The LangSmith dataset is a projection of the frozen pack, not a second pack.

Latitude and longitude are dropped here. The committed ``missions.jsonl`` remains
the contract the scorer reads. The dataset is named for the pack it holds, so a
regenerated pack lands in a new dataset instead of rewriting the old one under
experiments that were scored against it.

Nothing here imports LangSmith at module load. The SDK is imported only when a
client is built, so the eval scripts and their tests import without it.
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from pathlib import Path

DATASET_PREFIX: Final[str] = "suas-advisory-eval"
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


def dataset_name(path: Path) -> str:
    """Return ``suas-advisory-eval-<calculator version>-<12 hex of the pack's sha256>``."""
    versions = {str(row["calculator_version"]) for row in load_rows(path)}
    if len(versions) != 1:
        raise ValueError(f"fixture pack spans calculator versions {sorted(versions)}")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    return f"{DATASET_PREFIX}-{versions.pop()}-{digest}"


def client_from_env() -> Any:
    """Build a ``langsmith.Client`` from ``SUAS_LANGSMITH_*`` only.

    ``LANGSMITH_API_KEY`` is not read, so an ambient tracing configuration
    cannot silently become this credential.
    """
    key = os.environ.get("SUAS_LANGSMITH_API_KEY", "").strip()
    if not key:
        raise SystemExit("SUAS_LANGSMITH_API_KEY is required; this script is not part of CI")
    try:
        from langsmith import Client
    except ImportError as exc:
        raise SystemExit(
            "the LangSmith SDK is not installed: pip install langsmith==0.14.12"
        ) from exc
    endpoint = os.environ.get("SUAS_LANGSMITH_ENDPOINT", "").strip()
    if endpoint:
        return Client(api_key=key, api_url=endpoint)
    return Client(api_key=key)
