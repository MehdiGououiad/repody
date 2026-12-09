# ruff: noqa: T201 - a command-line tool reports what it fetched
"""Download the test plan's public datasets at their pinned revision, verified, outside git.

    uv run --locked python benchmarks/corpus/fetch.py            # every source
    uv run --locked python benchmarks/corpus/fetch.py cord payslips

Every file is checked against the checksum its host publishes for that revision: the LFS SHA-256 or
the git blob hash on Hugging Face, the MD5 on Zenodo. A file that doesn't match is deleted. Files land
in `benchmarks/corpus/.data/<source>/`, which git ignores, and `.data/manifest.json` records what was
fetched, from where, under which licence.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sources import ALLOWED_LICENCES, SOURCES, HuggingFace, Source, Zenodo

DATA = Path(__file__).resolve().parent / ".data"
HF = "https://huggingface.co"
_CHUNK = 1 << 20


class ChecksumError(RuntimeError):
    pass


def _git_blob_sha1(path: Path) -> str:
    digest = hashlib.sha1(f"blob {path.stat().st_size}\0".encode(), usedforsecurity=False)
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _digest(path: Path, algorithm: str) -> str:
    digest = hashlib.new(algorithm, usedforsecurity=False)
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _matches(path: Path, expected: tuple[str, str]) -> bool:
    kind, value = expected
    if not path.is_file():
        return False
    return (_git_blob_sha1(path) if kind == "git-sha1" else _digest(path, kind)) == value


def _download(client: httpx.Client, url: str, dest: Path, expected: tuple[str, str]) -> None:
    if _matches(dest, expected):
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".part")
    with client.stream("GET", url) as response, partial.open("wb") as out:
        response.raise_for_status()
        for chunk in response.iter_bytes(_CHUNK):
            out.write(chunk)
    if not _matches(partial, expected):
        partial.unlink()
        raise ChecksumError(f"{url}: the download doesn't match the published {expected[0]}")
    partial.replace(dest)


def _hf_checksums(
    client: httpx.Client, origin: HuggingFace, paths: list[str]
) -> dict[str, tuple[str, str]]:
    """The published checksum of each path at the pinned revision (paths-info endpoint)."""
    response = client.post(
        f"{HF}/api/datasets/{origin.repo}/paths-info/{origin.revision}", data={"paths": paths}
    )
    response.raise_for_status()
    found = {
        item["path"]: ("sha256", item["lfs"]["oid"]) if "lfs" in item else ("git-sha1", item["oid"])
        for item in response.json()
        if item["type"] == "file"
    }
    if missing := sorted(set(paths) - found.keys()):
        raise FileNotFoundError(f"{origin.repo}@{origin.revision} has no {missing}")
    return found


def fetch(source: Source, extra: tuple[str, ...] = (), client: httpx.Client | None = None) -> Path:
    """Fetch one source (its listed files plus `extra` paths) and return its folder."""
    if source.licence not in ALLOWED_LICENCES:
        raise ValueError(f"{source.name}: licence {source.licence} is not allowed")
    folder = DATA / source.name
    own = client is None
    client = client or httpx.Client(follow_redirects=True, timeout=httpx.Timeout(60, read=300))
    try:
        files: dict[str, str] = {}
        match source.origin:
            case HuggingFace() as origin:
                paths = list(dict.fromkeys((*origin.files, *extra)))
                for start in range(0, len(paths), 100):
                    batch = paths[start : start + 100]
                    for path, expected in _hf_checksums(client, origin, batch).items():
                        url = f"{HF}/datasets/{origin.repo}/resolve/{origin.revision}/{path}"
                        _download(client, url, folder / path, expected)
                        files[path] = f"{expected[0]}:{expected[1]}"
            case Zenodo() as origin:
                url = f"https://zenodo.org/api/records/{origin.record}/files/{origin.file}/content"
                _download(client, url, folder / origin.file, ("md5", origin.md5))
                files[origin.file] = f"md5:{origin.md5}"
        _record(source, files)
        return folder
    finally:
        if own:
            client.close()


def _record(source: Source, files: dict[str, str]) -> None:
    manifest_path = DATA / "manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8")) if manifest_path.is_file() else {}
    entry = manifest.get(source.name, {"files": {}})
    entry.update(
        origin=repr(source.origin),
        licence=source.licence,
        licence_url=source.licence_url,
        third_party_documents=source.third_party_documents,
        fetched_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )
    entry["files"].update(files)
    manifest[source.name] = entry
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", "utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download the test plan's public datasets, verified."
    )
    parser.add_argument("names", nargs="*", help="sources to fetch (default: all)")
    args = parser.parse_args()
    by_name = {source.name: source for source in SOURCES}
    if unknown := set(args.names) - by_name.keys():
        parser.error(f"unknown sources: {sorted(unknown)}; known: {sorted(by_name)}")
    for name in args.names or by_name:
        folder = fetch(by_name[name])
        print(f"{name}: {folder}")


if __name__ == "__main__":
    main()
