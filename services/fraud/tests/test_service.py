"""Fraud use cases: nothing is rejected automatically; edits and images go to a reviewer."""

from conftest import InMemoryStorage, InMemoryStore, png_bytes, source, tampered_pdf, text_pdf

from repody_common.contracts import (
    CaseRef,
    FraudPostVerifyInput,
    FraudPreCheckInput,
    FraudScanInput,
)
from repody_fraud.app.service import FraudService


def _case(storage: InMemoryStorage, data: bytes, *, mime: str = "application/pdf") -> CaseRef:
    ref = source(data, mime=mime)
    storage.objects[ref.storage_key] = data
    return CaseRef(case_id="case-1", account_id="acct-1", artifacts=[ref])


async def test_a_genuine_pdf_passes_with_its_preview(
    service: FraudService, storage: InMemoryStorage
) -> None:
    out = await service.run_scan(FraudScanInput(case=_case(storage, text_pdf())))
    assert out.findings == []
    assert (out.requires_four_eyes, out.short_circuit_recommended) == (False, False)
    assert out.decision_band == "auto_pass"
    assert [a.kind for a in out.generated_artifacts] == ["page_preview"]


async def test_an_edited_pdf_goes_to_review_never_rejected(
    service: FraudService, storage: InMemoryStorage
) -> None:
    out = await service.run_scan(
        FraudScanInput(case=_case(storage, tampered_pdf()), document_type="invoice")
    )
    assert out.requires_four_eyes is True
    assert out.short_circuit_recommended is False
    assert out.decision_band == "four_eyes_review"
    assert out.document_type == "invoice"
    assert {f.source_artifact_id for f in out.findings} == {"art-src"}


async def test_an_image_is_marked_not_inspected_and_reviewed(
    service: FraudService, storage: InMemoryStorage
) -> None:
    out = await service.run_scan(FraudScanInput(case=_case(storage, png_bytes(), mime="image/png")))
    assert out.incomplete_page_coverage is True
    assert out.requires_four_eyes is True
    assert len(out.generated_artifacts) == 1


async def test_post_verify_reuses_the_pre_check(
    service: FraudService, storage: InMemoryStorage, store: InMemoryStore
) -> None:
    case = _case(storage, tampered_pdf())
    pre = await service.run_pre_check(
        FraudPreCheckInput(case=case, artifacts=case.artifacts, stage_id="run-1:0")
    )
    assert pre.short_circuit_recommended is False
    post = await service.run_post_verify(
        FraudPostVerifyInput(
            case=case,
            artifacts=case.artifacts,
            pre_check_analysis_id=pre.analysis_id,
            stage_id="run-1:2",
        )
    )
    assert post.analysis_id == pre.analysis_id
    assert post.requires_four_eyes is True
    assert len(store.analyses) == 1


async def test_a_retried_stage_returns_the_stored_analysis(
    service: FraudService, storage: InMemoryStorage
) -> None:
    case = _case(storage, text_pdf())
    first = await service.run_scan(FraudScanInput(case=case, stage_id="run-2:0"))
    keys = set(storage.objects)
    again = await service.run_scan(FraudScanInput(case=case, stage_id="run-2:0"))
    assert again.analysis_id == first.analysis_id
    assert set(storage.objects) == keys
