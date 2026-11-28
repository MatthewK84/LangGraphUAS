#!/usr/bin/env python3
"""Upsert the frozen pack into the LangSmith dataset ``suas-advisory-eval``.

Manual. Not part of pull-request CI. Coordinates are removed by
``langsmith_contract`` before anything is sent. The key is
``SUAS_LANGSMITH_API_KEY``; ``LANGSMITH_API_KEY`` is not read, so an ambient
tracing configuration cannot silently become this script's credential.

    python3 eval/sync_langsmith_dataset.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Protocol

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from langsmith_contract import DATASET_NAME, examples_for  # noqa: E402

FIXTURES = ROOT / "fixtures" / "missions.jsonl"


class _Dataset:
    id: str


class DatasetClient(Protocol):
    """The slice of ``langsmith.Client`` this sync uses."""

    def has_dataset(self, *, dataset_name: str) -> bool:
        """Return whether the dataset already exists."""
        ...

    def read_dataset(self, *, dataset_name: str) -> Any:
        """Return the existing dataset."""
        ...

    def create_dataset(self, dataset_name: str, *, description: str) -> Any:
        """Create the dataset and return it."""
        ...

    def list_examples(self, *, dataset_id: str) -> Any:
        """Yield examples already in the dataset."""
        ...

    def create_example(self, **kwargs: Any) -> Any:
        """Add one example."""
        ...

    def update_example(self, example_id: str, **kwargs: Any) -> Any:
        """Replace one example's inputs, outputs and metadata."""
        ...


def apply_sync(client: DatasetClient, examples: list[dict[str, Any]]) -> dict[str, int]:
    """Create or update one example per fixture. Return the counts."""
    if client.has_dataset(dataset_name=DATASET_NAME):
        dataset = client.read_dataset(dataset_name=DATASET_NAME)
    else:
        dataset = client.create_dataset(
            DATASET_NAME,
            description=(
                "Frozen sUAS mission fixtures. Latitude and longitude are omitted. "
                "eval/fixtures/missions.jsonl is the contract."
            ),
        )
    existing: dict[str, str] = {}
    for example in client.list_examples(dataset_id=dataset.id):
        metadata = example.metadata or {}
        fixture_id = metadata.get("fixture_id")
        if fixture_id:
            existing[str(fixture_id)] = str(example.id)
    created = 0
    updated = 0
    for example in examples:
        fixture_id = str(example["metadata"]["fixture_id"])
        fields = {
            "inputs": example["inputs"],
            "outputs": example["outputs"],
            "metadata": example["metadata"],
        }
        prior = existing.get(fixture_id)
        if prior is None:
            client.create_example(dataset_id=dataset.id, **fields)
            created += 1
        else:
            client.update_example(prior, **fields)
            updated += 1
    return {"created": created, "updated": updated}


def _client() -> Any:
    key = os.environ.get("SUAS_LANGSMITH_API_KEY", "").strip()
    if not key:
        raise SystemExit("SUAS_LANGSMITH_API_KEY is required; this script is not part of CI")
    from langsmith import Client

    endpoint = os.environ.get("SUAS_LANGSMITH_ENDPOINT", "").strip()
    if endpoint:
        return Client(api_key=key, api_url=endpoint)
    return Client(api_key=key)


def main() -> int:
    """Upsert the committed pack and print how many examples moved."""
    counts = apply_sync(_client(), examples_for(FIXTURES))
    print(f"dataset {DATASET_NAME}: created {counts['created']}, updated {counts['updated']}")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
