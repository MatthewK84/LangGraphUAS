"""Public eval datasets: license, pins, attribution, and the committed derivatives.

A dataset enters eval/datasets/manifest.json only with a license read from the
publisher's own record and every byte pinned. These tests hold the committed
side of that bargain; the download side is eval/datasets/fetch.py.
"""

import csv
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from suas.errors import EvalDataError
from suas.eval.reality import parse_flight

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "eval"))
sys.path.insert(0, str(ROOT / "eval" / "datasets"))

import fetch  # noqa: E402
import reality_check  # noqa: E402

MANIFEST: dict[str, Any] = json.loads((ROOT / "eval/datasets/manifest.json").read_text())
DATASETS: list[dict[str, Any]] = MANIFEST["datasets"]
HEX64 = re.compile(r"^[0-9a-f]{64}$")
HEX32 = re.compile(r"^[0-9a-f]{32}$")
OPEN_LICENSES = {"CC BY 4.0", "CC0 1.0", "CC BY-SA 4.0", "ODC-By 1.0", "PDDL 1.0"}


def _derived() -> list[dict[str, Any]]:
    return [item for dataset in DATASETS for item in dataset["derived"]]


def test_there_is_a_dataset() -> None:
    assert DATASETS


@pytest.mark.parametrize("dataset", DATASETS, ids=lambda d: d["id"])
def test_each_dataset_names_an_open_license_and_where_it_was_read(dataset: dict[str, Any]) -> None:
    assert dataset["license"] in OPEN_LICENSES
    assert dataset["license_url"].startswith("https://creativecommons.org/") or dataset[
        "license_url"
    ].startswith("https://opendatacommons.org/")
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", dataset["license_checked_at"])
    assert dataset["license_checked_from"]
    assert dataset["doi"]
    assert dataset["citation"]


@pytest.mark.parametrize("dataset", DATASETS, ids=lambda d: d["id"])
def test_every_fetched_file_is_pinned_and_https(dataset: dict[str, Any]) -> None:
    for item in dataset["files"]:
        assert item["url"].startswith("https://"), item["name"]
        assert HEX64.match(item["sha256"]), item["name"]
        assert HEX32.match(item["md5"]), item["name"]
        assert item["bytes"] > 0, item["name"]


@pytest.mark.parametrize("item", _derived(), ids=lambda d: d["path"])
def test_every_derived_table_is_committed_and_matches_its_pin(item: dict[str, Any]) -> None:
    path = ROOT / item["path"]
    assert path.is_file(), item["path"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"]
    assert (ROOT / item["produced_by"]).is_file()


@pytest.mark.parametrize("dataset", DATASETS, ids=lambda d: d["id"])
def test_derived_tables_are_attributed_beside_them(dataset: dict[str, Any]) -> None:
    for item in dataset["derived"]:
        readme = (ROOT / item["path"]).parent / "README.md"
        text = readme.read_text(encoding="utf-8")
        assert Path(item["path"]).name in text
        assert dataset["license"] in text
        assert dataset["doi"] in text


def test_every_row_of_the_m100_table_parses() -> None:
    path = ROOT / "eval/datasets/derived/m100_flights.csv"
    with path.open(encoding="utf-8", newline="") as handle:
        flights = [parse_flight(row) for row in csv.DictReader(handle)]
    assert len(flights) == 209
    assert len({f.flight for f in flights}) == 209


def test_the_download_cache_is_never_committed() -> None:
    assert "eval/datasets/.cache/" in (ROOT / ".gitignore").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "url", ["http://example.org/a.zip", "ftp://example.org/a.zip", "https:///nohost"]
)
def test_the_fetcher_refuses_anything_but_https(url: str) -> None:
    with pytest.raises(EvalDataError):
        fetch.require_https(url)


def test_the_fetcher_reads_the_pins_it_will_check() -> None:
    dataset = fetch.load_dataset(fetch.MANIFEST, "cmu_m100_delivery")
    names = {pinned.name for pinned in fetch.pinned_files(dataset)}
    assert {"parameters.csv", "flights.zip"} <= names


def test_a_file_that_differs_from_its_pin_does_not_match(tmp_path: Path) -> None:
    target = tmp_path / "parameters.csv"
    target.write_bytes(b"flight,speed\n")
    pinned = fetch.PinnedFile(
        name="parameters.csv", url="https://x.test/p", size_bytes=13, md5="0" * 32, sha256="0" * 64
    )
    assert not fetch.matches_pin(target, pinned)
    size, md5, sha256 = fetch.file_digests(target)
    assert fetch.matches_pin(
        target, fetch.PinnedFile("parameters.csv", "https://x.test/p", size, md5, sha256)
    )


def test_the_reality_check_refuses_a_table_that_moved(tmp_path: Path) -> None:
    table = ROOT / "eval/datasets/derived/m100_flights.csv"
    tampered = tmp_path / "m100_flights.csv"
    tampered.write_bytes(table.read_bytes().replace(b",R1,", b",R2,", 1))
    manifest = tmp_path / "manifest.json"
    entry = json.loads(json.dumps(MANIFEST))
    entry["datasets"][0]["derived"][0]["path"] = tampered.relative_to(tmp_path).as_posix()
    manifest.write_text(json.dumps(entry))
    with pytest.raises(EvalDataError, match="does not match the pin"):
        reality_check.load_report(manifest=manifest, derived=tampered, root=tmp_path)


def test_the_committed_report_was_built_from_the_pinned_table() -> None:
    pinned = _derived()[0]["sha256"]
    for path in (
        ROOT / "eval/baselines/reality.json",
        *ROOT.glob("eval/reality/*/m100.json"),
    ):
        report = json.loads(path.read_text(encoding="utf-8"))
        assert report["derived_sha256"] == pinned, path
        assert report["dataset"] == "cmu_m100_delivery", path
