"""The download checks: a file is kept only when it matches the checksum its host publishes."""

import hashlib
from pathlib import Path

import pytest
from fetch import _git_blob_sha1, _matches
from sources import ALLOWED_LICENCES, SOURCES, HuggingFace, Source


def test_git_blob_hash_matches_git(tmp_path: Path) -> None:
    path = tmp_path / "LICENSE"
    path.write_bytes(b"CC BY 4.0\n")
    assert (
        _git_blob_sha1(path) == "babc1cb1171f0b429715eaf5c8fd529cf96df7a8"
    )  # `git hash-object` of the same bytes


def test_a_file_is_kept_only_when_its_checksum_matches(tmp_path: Path) -> None:
    path = tmp_path / "data.parquet"
    path.write_bytes(b"rows")
    good = hashlib.sha256(b"rows").hexdigest()
    assert _matches(path, ("sha256", good))
    assert not _matches(path, ("sha256", "0" * 64))
    assert not _matches(tmp_path / "missing", ("sha256", good))


@pytest.mark.parametrize("source", SOURCES, ids=lambda s: s.name)
def test_every_source_is_pinned_and_allowed(source: Source) -> None:
    assert source.licence in ALLOWED_LICENCES
    if isinstance(source.origin, HuggingFace):
        assert len(source.origin.revision) == 40
