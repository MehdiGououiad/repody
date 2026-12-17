"""Why a waiting case needs a person, as its row in the list says it."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.contracts import ExtractionMeta, IdpDocumentExtraction, ValueCheck
from repody_core.domain.review_reasons import ReviewReason, reading_reasons, waiting_reasons
from repody_core.infra.models import ApprovalTask, Case, PipelineRun, PipelineStageResult
from repody_core.infra.repository import SqlCoreStore


def _report(**meta: Any) -> IdpDocumentExtraction:
    read = {"fields_extracted": 1, "pages_rendered": 1, "pages_sent": 1}
    return IdpDocumentExtraction(fields={"total": 1}, meta=ExtractionMeta(**{**read, **meta}))


def _kinds(reasons: list[ReviewReason]) -> list[tuple[str, int]]:
    return [(reason.kind, reason.count) for reason in reasons]


def test_a_clean_reading_gives_no_reason() -> None:
    assert reading_reasons([_report()], {"passed": 2}) == []


def test_a_reading_says_what_to_look_at_the_most_serious_first() -> None:
    reports = [_report(error="cut off"), _report(invoice_count=2), _report(pages_rendered=3)]
    assert _kinds(reading_reasons(reports, {"failed": 2, "skipped": 1, "error": 1})) == [
        ("unreadable", 1),
        ("several_invoices", 1),
        ("pages_not_read", 1),
        ("rules_failed", 2),
        ("rules_not_checked", 2),
    ]


def test_an_empty_required_field_is_not_counted_as_a_value_to_check() -> None:
    report = _report()
    report.fields["number"] = None
    report.checks["total"] = ValueCheck(status="mismatch")
    report.checks["number"] = ValueCheck(status="not_checked", reason="required")
    assert _kinds(reading_reasons([report], {})) == [("required_empty", 1), ("values", 1)]


def test_only_the_steps_that_asked_for_a_person_give_reasons() -> None:
    values = {"documents": [], "review_reasons": [{"kind": "values", "count": 3}]}
    assert _kinds(waiting_reasons([(True, {}), (True, values)])) == [
        ("authenticity", 1),
        ("values", 3),
    ]
    assert _kinds(waiting_reasons([(False, {}), (False, values)])) == [("approval", 1)]
    assert _kinds(waiting_reasons([])) == [("approval", 1)]


def test_a_reading_older_than_the_reasons_claims_none() -> None:
    assert waiting_reasons([(True, {"documents": []})]) == []


async def test_the_list_gives_the_reasons_since_the_last_approval(
    core_store: SqlCoreStore, db_session: AsyncSession
) -> None:
    def at(minute: int) -> datetime:
        return datetime(2026, 12, 17, 10, minute, tzinfo=UTC)

    for name in ("first", "second", "done"):
        status = "completed" if name == "done" else "waiting_maker"
        db_session.add(Case(id=name, account_id="a", status=status, created_at=at(0)))
        await db_session.flush()
        db_session.add(
            PipelineRun(
                id=f"run-{name}",
                case_id=name,
                account_id="a",
                status="done" if name == "done" else "waiting_approval",
                created_at=at(0),
            )
        )
        await db_session.flush()
        for index, output in enumerate(({}, {"review_reasons": [{"kind": "values", "count": 2}]})):
            db_session.add(
                PipelineStageResult(
                    id=f"stage-{name}-{index}",
                    pipeline_run_id=f"run-{name}",
                    case_id=name,
                    account_id="a",
                    stage_index=index,
                    stage_kind="idp_documents" if index else "fraud_pre_check",
                    requires_four_eyes=True,
                    output=output,
                    created_at=at(10 * index),
                )
            )
    # The second case's authenticity was already approved, before its documents were read.
    db_session.add(
        ApprovalTask(
            id="approval",
            case_id="second",
            stage_name="fraud_review",
            status="approved",
            payload_sha256="0" * 64,
            maker_sub="maker",
            checker_sub="checker",
            checker_decided_at=at(5),
        )
    )
    await db_session.commit()

    cases = {case.id: case for case in (await core_store.list_cases(account="a")).items}
    assert _kinds(cases["first"].waiting_for) == [("authenticity", 1), ("values", 2)]
    assert _kinds(cases["second"].waiting_for) == [("values", 2)]
    assert cases["done"].waiting_for == []
    for name, listed in cases.items():
        shown = await core_store.get_case(name, account="a")
        assert shown is not None
        assert shown.waiting_for == listed.waiting_for
