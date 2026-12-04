"""Unit tests for the IDP stage contract schemas and output builder."""

import hashlib
from unittest.mock import AsyncMock, Mock

import pytest
from repody_common.contracts import CONTRACT_VERSION, ArtifactRef, CaseRef, IdpStageInput

from repody.app import stage
from repody.app.errors import AppError
from repody.app.stage import _normalize_locale, build_stage_output
from repody.infra.models import ExtractedField, Run, RunDocument
from repody.infra.storage import ObjectTooLargeError, S3Store
from repody.settings import get_settings


def _artifact(artifact_id: str = "art-1") -> ArtifactRef:
    return ArtifactRef(
        artifact_id=artifact_id,
        module="core",
        kind="source_document",
        storage_key=f"cases/case-1/{artifact_id}.pdf",
        sha256="a" * 64,
        mime_type="application/pdf",
        byte_size=1234,
    )


def test_stage_input_defaults_and_contract_version() -> None:
    artifact = _artifact()
    payload = IdpStageInput(
        case=CaseRef(case_id="case-1", account_id="acc-1", artifacts=[artifact]),
        workflow_id="wf-1",
        artifacts=[artifact],
    )
    assert payload.contract_version == CONTRACT_VERSION
    assert payload.case.input_payload == {}


def test_build_stage_output_handles_unique_and_duplicate_document_types() -> None:
    run = Run(
        id="run-1",
        workflow_id="wf-1",
        source="api",
        status="done",
        outcome="warning",
        definition={},
    )
    run.documents = [
        RunDocument(
            id="rdoc-1",
            run_id="run-1",
            position=0,
            document_id="d-inv",
            document_type="Invoice",
            file_name="inv.pdf",
            mime_type="application/pdf",
            storage_key="runs/run-1/0",
            extraction={
                "pages_sent": 2,
                "fields_extracted": 1,
                "second_read": "disagreed",
                "unconfirmed": {"total_amount": 5000},
            },
            fields=[
                ExtractedField(
                    id="f1",
                    position=0,
                    key="total_amount",
                    type="number",
                    value=6000,
                    flagged=True,
                )
            ],
        ),
        RunDocument(
            id="rdoc-2",
            run_id="run-1",
            position=1,
            document_id="d-id-1",
            document_type="IDCard",
            file_name="front.png",
            mime_type="image/png",
            storage_key="runs/run-1/1",
            extraction={"pages_sent": 1, "fields_extracted": 1},
            fields=[
                ExtractedField(
                    id="f2",
                    position=0,
                    key="full_name",
                    type="string",
                    value="Alice",
                    flagged=False,
                )
            ],
        ),
        RunDocument(
            id="rdoc-3",
            run_id="run-1",
            position=2,
            document_id="d-id-2",
            document_type="IDCard",
            file_name="back.png",
            mime_type="image/png",
            storage_key="runs/run-1/2",
            extraction={"pages_sent": 1, "fields_extracted": 1},
            fields=[
                ExtractedField(
                    id="f3",
                    position=0,
                    key="mrz",
                    type="string",
                    value="P<FRA",
                    flagged=False,
                )
            ],
        ),
    ]

    output = build_stage_output(run, locale="fr-FR")
    assert output.idp_run_id == "run-1"
    assert output.outcome == "warning"
    assert output.pages_processed == 4
    assert output.flagged_fields == ["Invoice.total_amount"]
    assert output.extracted_data == {
        "Invoice": {"total_amount": 6000},
        "IDCard_1": {"full_name": "Alice"},
        "IDCard_2": {"mrz": "P<FRA"},
    }
    assert output.document_context.keys() == output.extracted_data.keys()
    invoice = output.document_context["Invoice"]
    assert invoice.document_type == "Invoice"
    assert invoice.locale == "fr-FR"
    assert invoice.second_read == "disagreed"
    assert invoice.unconfirmed_fields == ["total_amount"]
    assert output.document_context["IDCard_2"].second_read is None


def test_build_stage_output_requires_done_run() -> None:
    run = Run(
        id="run-failed",
        workflow_id="wf-1",
        source="api",
        status="failed",
        outcome=None,
        error="Model timeout",
        definition={},
    )
    with pytest.raises(AppError) as exc_info:
        build_stage_output(run)
    assert exc_info.value.status_code == 500
    assert "Model timeout" in exc_info.value.detail


def test_document_keys_preserve_all_extractions_when_names_collide() -> None:
    run = Run(id="run-1", status="done", outcome="passed")
    # The first generated key collides with a literal type. Its workflow document ID
    # also names another document, so using that ID directly would lose data again.
    docs = [
        ("receipt", "Invoice"),
        ("back", "Invoice"),
        ("other", "Invoice_0"),
        ("tail", "receipt"),
    ]
    run.documents = [
        RunDocument(
            document_id=document_id,
            document_type=document_type,
            position=position,
            extraction={},
            fields=[ExtractedField(key="amount", value=position, flagged=position == 0)],
        )
        for position, (document_id, document_type) in enumerate(docs)
    ]

    output = build_stage_output(run)
    amounts = {key: fields["amount"] for key, fields in output.extracted_data.items()}
    assert amounts == {"receipt_1": 0, "Invoice_1": 1, "Invoice_0": 2, "receipt": 3}
    assert output.flagged_fields == ["receipt_1.amount"]
    assert {key: ctx.document_type for key, ctx in output.document_context.items()} == {
        key: docs[position][1] for key, position in amounts.items()
    }
    assert build_stage_output(run) == output


def test_normalize_locale_accepts_bcp47_and_rejects_garbage() -> None:
    assert _normalize_locale(" en_GB ") == "en-GB"
    assert _normalize_locale("fr-FR") == "fr-FR"
    assert _normalize_locale("not a locale!!!") is None
    assert _normalize_locale("x" * 40) is None
    assert _normalize_locale(123) is None


async def test_stage_limits_total_bytes_when_artifact_sizes_are_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = b"abc"
    first = _artifact("first").model_copy(
        update={"sha256": hashlib.sha256(raw).hexdigest(), "byte_size": 0}
    )
    second = _artifact("second").model_copy(update={"byte_size": 0})
    settings = get_settings()
    monkeypatch.setattr(settings, "max_upload_bytes", 4)
    monkeypatch.setattr(settings, "max_request_bytes", 5)
    store = Mock()
    store.get = AsyncMock(side_effect=[raw, ObjectTooLargeError()])
    monkeypatch.setattr(stage, "get_store", lambda: store)

    with pytest.raises(AppError) as exc:
        await stage._load_verified_uploads([first, second])

    assert exc.value.status_code == 413
    assert [call.kwargs["max_bytes"] for call in store.get.await_args_list] == [4, 2]


async def test_s3_bounded_read_closes_body_even_if_reported_length_is_inaccurate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = Mock()
    body.read.return_value = b"abcd"
    client = Mock()
    client.get_object.return_value = {"Body": body, "ContentLength": 3}
    monkeypatch.setattr("repody.infra.storage.boto3.client", lambda *args, **kwargs: client)
    store = S3Store()

    with pytest.raises(ObjectTooLargeError):
        await store.get("known-key", max_bytes=3)

    body.read.assert_called_once_with(4)
    body.close.assert_called_once_with()


async def test_s3_ensure_bucket_uses_region_and_handles_concurrent_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from botocore.exceptions import ClientError

    client = Mock()
    client.head_bucket.side_effect = ClientError(
        {"Error": {"Code": "404", "Message": "Not Found"}}, "HeadBucket"
    )
    client.create_bucket.side_effect = ClientError(
        {"Error": {"Code": "BucketAlreadyOwnedByYou", "Message": "Exists"}}, "CreateBucket"
    )
    monkeypatch.setattr("repody.infra.storage.boto3.client", lambda *args, **kwargs: client)
    settings = get_settings()
    monkeypatch.setattr(settings, "s3_region", "eu-west-3")
    store = S3Store()

    await store.ensure_bucket()

    client.create_bucket.assert_called_once_with(
        Bucket=settings.s3_bucket,
        CreateBucketConfiguration={"LocationConstraint": "eu-west-3"},
    )


async def test_s3_get_handles_none_content_length_and_negative_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = Mock()
    body.read.return_value = b"ok"
    client = Mock()
    client.get_object.return_value = {"Body": body, "ContentLength": None}
    monkeypatch.setattr("repody.infra.storage.boto3.client", lambda *args, **kwargs: client)
    store = S3Store()

    assert await store.get("k", max_bytes=10) == b"ok"

    with pytest.raises(ObjectTooLargeError):
        await store.get("k", max_bytes=-1)
