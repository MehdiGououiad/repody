"""Submission identity is independent of database and transport serialization."""

import pytest

from repody_core.app.cases import SourceUpload
from repody_core.app.submissions import submission_identity
from repody_core.domain.errors import ConflictError, InvalidInputError

_FILES = (SourceUpload("invoice.pdf", b"%PDF-sample", "application/pdf"),)


def test_request_identity_ignores_json_key_order_and_preserves_large_integers() -> None:
    original = submission_identity(" key ", _FILES, extracted_data={"id": 2**53, "total": 5})
    retry = submission_identity("key", _FILES, extracted_data={"total": 5, "id": 2**53})
    changed = submission_identity("key", _FILES, extracted_data={"total": 5, "id": 2**53 + 1})
    assert original is not None
    assert changed is not None
    assert original == retry
    with pytest.raises(InvalidInputError, match="different inputs"):
        changed.verify_retry(original.request_sha256)


def test_existing_key_without_a_fingerprint_requires_reconciliation() -> None:
    identity = submission_identity("key", _FILES)
    assert identity is not None
    with pytest.raises(ConflictError, match="original run"):
        identity.verify_retry(None)


def test_an_absent_key_skips_fingerprinting() -> None:
    assert submission_identity(" ", _FILES) is None
    assert submission_identity(None, _FILES) is None
