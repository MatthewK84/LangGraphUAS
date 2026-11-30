#!/usr/bin/env python3
"""Upsert the frozen pack into ``suas-advisory-eval-<version>-<pack digest>``.

Manual. Not part of pull-request CI. Coordinates are removed by
``langsmith_contract`` before anything is sent. The key is
``SUAS_LANGSMITH_API_KEY``; ``LANGSMITH_API_KEY`` is not read, so an ambient
tracing configuration cannot silently become this script's credential.

    python3 eval/sync_langsmith_dataset.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Protocol

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from langsmith_contract import client_from_env, dataset_name, examples_for  # noqa: E402

FIXTURES = ROOT / "fixtures" / "missions.jsonl"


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


def _existing(client: DatasetClient, dataset_id: str) -> dict[str, Any]:
    """Return the dataset's examples keyed by the fixture they quote."""
    found: dict[str, Any] = {}
    for example in client.list_examples(dataset_id=dataset_id):
        fixture_id = (example.metadata or {}).get("fixture_id")
        if fixture_id:
            found[str(fixture_id)] = example
    return found


def _unchanged(prior: Any, fields: dict[str, Any]) -> bool:
    """Return whether an example already holds these fields.

    Metadata is compared on the keys this script writes; the service may add
    its own.
    """
    metadata = prior.metadata or {}
    return (
        prior.inputs == fields["inputs"]
        and prior.outputs == fields["outputs"]
        and all(metadata.get(key) == value for key, value in fields["metadata"].items())
    )


def _dataset(client: DatasetClient, name: str) -> Any:
    if client.has_dataset(dataset_name=name):
        return client.read_dataset(dataset_name=name)
    return client.create_dataset(
        name,
        description=(
            "Frozen sUAS mission fixtures. Latitude and longitude are omitted. "
            "eval/fixtures/missions.jsonl is the contract."
        ),
    )


def apply_sync(
    client: DatasetClient, examples: list[dict[str, Any]], *, name: str
) -> dict[str, int]:
    """Create or update one example per fixture; leave matching ones alone.

    Running it twice ends in the same dataset, and the second run writes nothing.
    """
    dataset = _dataset(client, name)
    existing = _existing(client, dataset.id)
    counts = {"created": 0, "updated": 0, "unchanged": 0}
    for example in examples:
        fields = {key: example[key] for key in ("inputs", "outputs", "metadata")}
        prior = existing.get(str(example["metadata"]["fixture_id"]))
        if prior is None:
            client.create_example(dataset_id=dataset.id, **fields)
            counts["created"] += 1
        elif _unchanged(prior, fields):
            counts["unchanged"] += 1
        else:
            client.update_example(prior.id, **fields)
            counts["updated"] += 1
    return counts


def main() -> int:
    """Upsert the committed pack and print how many examples moved."""
    name = dataset_name(FIXTURES)
    counts = apply_sync(client_from_env(), examples_for(FIXTURES), name=name)
    print(  # noqa: T201
        f"dataset {name}: created {counts['created']}, "
        f"updated {counts['updated']}, unchanged {counts['unchanged']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
