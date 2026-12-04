#!/usr/bin/env python3
"""Download a dataset named in eval/datasets/manifest.json and verify every byte.

Workstation only. CI never runs this: the reality-check track reads the small
derived table committed under eval/datasets/derived/, and this script is how the
inputs to that table are reproduced.

    python3 -I eval/datasets/fetch.py cmu_m100_delivery

Files land in eval/datasets/.cache/<dataset_id>/, which git ignores. Each one is
checked against the size, MD5 and SHA-256 pinned in the manifest. A mismatch
deletes the download and fails loud rather than leaving a file that looks
fetched. Only https is followed, on redirect as well. Nothing downloaded is
executed or imported, so run anything that reads it with ``python3 -I``.
"""

import argparse
import hashlib
import json
import sys
import time
import urllib.request
from dataclasses import dataclass
from email.message import Message
from pathlib import Path
from typing import IO, Final
from urllib.error import URLError
from urllib.parse import urlsplit

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from suas.errors import EvalDataError  # noqa: E402

DATASETS_DIR: Final[Path] = Path(__file__).resolve().parent
MANIFEST: Final[Path] = DATASETS_DIR / "manifest.json"
CACHE_DIR: Final[Path] = DATASETS_DIR / ".cache"

_ATTEMPTS: Final[int] = 3
_BACKOFF_S: Final[float] = 2.0
_TIMEOUT_S: Final[float] = 120.0
_CHUNK_BYTES: Final[int] = 1 << 20


@dataclass(frozen=True)
class PinnedFile:
    """One file of a dataset, as the manifest pins it."""

    name: str
    url: str
    size_bytes: int
    md5: str
    sha256: str


def load_dataset(manifest: Path, dataset_id: str) -> dict[str, object]:
    """Return one dataset's manifest entry, or raise naming what is missing."""
    try:
        raw: dict[str, object] = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvalDataError(f"cannot read {manifest}: {exc}") from exc
    datasets: object = raw.get("datasets")
    if not isinstance(datasets, list):
        raise EvalDataError(f"{manifest} has no datasets list")
    for entry in datasets:
        if isinstance(entry, dict) and entry.get("id") == dataset_id:
            return entry
    raise EvalDataError(f"dataset {dataset_id!r} is not in {manifest}")


def pinned_files(dataset: dict[str, object]) -> list[PinnedFile]:
    """Return the files a dataset entry pins, validated."""
    files: object = dataset.get("files")
    if not isinstance(files, list) or not files:
        raise EvalDataError(f"dataset {dataset.get('id')!r} pins no files")
    pinned: list[PinnedFile] = []
    for item in files:
        if not isinstance(item, dict):
            raise EvalDataError("a pinned file entry is not an object")
        try:
            pinned.append(
                PinnedFile(
                    name=str(item["name"]),
                    url=str(item["url"]),
                    size_bytes=int(item["bytes"]),
                    md5=str(item["md5"]),
                    sha256=str(item["sha256"]),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise EvalDataError(f"pinned file entry is incomplete: {item}") from exc
    return pinned


def require_https(url: str) -> None:
    """Raise unless ``url`` is an https URL with a host."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise EvalDataError(f"refusing non-https URL: {url}")


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only when it stays on https."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> urllib.request.Request | None:
        require_https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def file_digests(path: Path) -> tuple[int, str, str]:
    """Return size, MD5 and SHA-256 of a file, read in chunks."""
    md5 = hashlib.md5(usedforsecurity=False)
    sha256 = hashlib.sha256()
    size: int = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK_BYTES), b""):
            size += len(chunk)
            md5.update(chunk)
            sha256.update(chunk)
    return size, md5.hexdigest(), sha256.hexdigest()


def matches_pin(path: Path, pinned: PinnedFile) -> bool:
    """Return whether a file on disk is exactly the pinned one."""
    if not path.is_file():
        return False
    return file_digests(path) == (pinned.size_bytes, pinned.md5, pinned.sha256)


def _download_once(opener: urllib.request.OpenerDirector, url: str, target: Path) -> None:
    """Stream one URL to ``target``."""
    # The URL is the manifest's, checked by require_https before this runs,
    # and every redirect is checked again by _HttpsOnlyRedirect.
    with opener.open(url, timeout=_TIMEOUT_S) as response, target.open("wb") as out:
        for chunk in iter(lambda: response.read(_CHUNK_BYTES), b""):
            out.write(chunk)


def fetch_file(pinned: PinnedFile, directory: Path) -> Path:
    """Return the verified local copy of one pinned file, downloading if needed."""
    target: Path = directory / pinned.name
    if matches_pin(target, pinned):
        return target
    require_https(pinned.url)
    opener = urllib.request.build_opener(_HttpsOnlyRedirect)
    partial: Path = directory / f"{pinned.name}.part"
    last_error: str = "no attempt made"
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            _download_once(opener, pinned.url, partial)
        except (URLError, TimeoutError, OSError) as exc:
            last_error = str(exc)
            partial.unlink(missing_ok=True)
            time.sleep(_BACKOFF_S * attempt)
            continue
        if not matches_pin(partial, pinned):
            partial.unlink(missing_ok=True)
            raise EvalDataError(f"{pinned.name} does not match its pinned size and hashes")
        partial.replace(target)
        return target
    raise EvalDataError(f"{pinned.name}: {_ATTEMPTS} attempts failed, last: {last_error}")


def fetch(dataset_id: str, cache_dir: Path = CACHE_DIR, manifest: Path = MANIFEST) -> list[Path]:
    """Return verified local paths for every file a dataset pins."""
    dataset: dict[str, object] = load_dataset(manifest, dataset_id)
    directory: Path = cache_dir / dataset_id
    directory.mkdir(parents=True, exist_ok=True)
    return [fetch_file(pinned, directory) for pinned in pinned_files(dataset)]


def _emit(text: str, *, error: bool = False) -> None:
    """Write one line to stdout, or stderr for a failure."""
    print(text, file=sys.stderr if error else sys.stdout)


def main() -> int:
    """Fetch one dataset and print where each file landed."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset_id", help="an id from eval/datasets/manifest.json")
    parsed = parser.parse_args()
    try:
        paths: list[Path] = fetch(parsed.dataset_id)
    except EvalDataError as exc:
        _emit(f"fetch failed: {exc}", error=True)
        return 1
    for path in paths:
        _emit(str(path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
