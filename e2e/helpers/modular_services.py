"""Self-contained SQLite + local-artifact launcher for modular E2E tests.

Runs the real ``repody-core`` and ``repody-fraud`` FastAPI applications over uvicorn
backed by temporary SQLite databases and local artifact directories so full-stack
Playwright tests run cleanly in CI and on developer laptops with zero external
Postgres, S3, Hatchet, or GPU dependencies.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import threading
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from repody_common.contracts import ArtifactRef, FourEyesDecision, FraudFinding, FraudSeverity
from repody_common.entitlements import LicenseClaims, ModuleId, sign_license_token
from repody_common.ids import new_id


def _dt(raw: str | None) -> datetime | None:
    return datetime.fromisoformat(raw) if raw else None


_SELECT_APPROVAL_BY_ID = "SELECT * FROM approval_tasks WHERE id = ?"


class _NoopEngine:
    async def dispose(self) -> None:
        await asyncio.sleep(0)


class SqliteCoreStore:
    """In-memory SQLite ``CoreStore`` with DB-level Four-Eyes CHECK constraint and SHA-256 chain."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS cases (
                    id TEXT PRIMARY KEY,
                    account_id TEXT,
                    external_ref TEXT,
                    input_payload TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                    module TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    storage_key TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    byte_size INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pipeline_runs (
                    id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                    stages TEXT NOT NULL,
                    status TEXT NOT NULL,
                    hatchet_run_id TEXT,
                    created_at TEXT NOT NULL,
                    finished_at TEXT
                );
                CREATE TABLE IF NOT EXISTS approval_tasks (
                    id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                    stage_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload_snapshot TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    maker_sub TEXT,
                    maker_note TEXT NOT NULL DEFAULT '',
                    maker_decided_at TEXT,
                    checker_sub TEXT,
                    checker_note TEXT NOT NULL DEFAULT '',
                    checker_decided_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    CONSTRAINT ck_approval_tasks_four_eyes_distinct_actors
                        CHECK (checker_sub IS NULL OR maker_sub IS NULL OR checker_sub <> maker_sub)
                );
                CREATE TABLE IF NOT EXISTS field_overrides (
                    id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                    approval_task_id TEXT NOT NULL REFERENCES approval_tasks(id) ON DELETE CASCADE,
                    field_path TEXT NOT NULL,
                    before_value TEXT,
                    after_value TEXT,
                    actor_sub TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT UNIQUE NOT NULL,
                    actor_sub TEXT NOT NULL,
                    account_id TEXT,
                    module TEXT NOT NULL,
                    action TEXT NOT NULL,
                    resource_id TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def ping_sync(self) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT 1").fetchone()
            return bool(row)

    def _append_audit_locked(
        self,
        *,
        actor_sub: str,
        account_id: str | None,
        module: str,
        action: str,
        resource_id: str,
        detail: dict[str, Any],
    ) -> None:
        from repody_core.schemas.hashing import GENESIS_HASH, compute_event_hash

        prev_row = self._conn.execute(
            "SELECT event_hash FROM audit_events ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        prev_hash = str(prev_row["event_hash"]) if prev_row else GENESIS_HASH
        event_id = new_id("evt")
        now = datetime.now(UTC)
        created_iso = now.isoformat()
        event_hash = compute_event_hash(
            prev_hash,
            event_id=event_id,
            actor_sub=actor_sub,
            account_id=account_id,
            module=module,
            action=action,
            resource_id=resource_id,
            detail=detail,
            created_at_iso=created_iso,
        )
        self._conn.execute(
            """
            INSERT INTO audit_events (
                id, actor_sub, account_id, module, action, resource_id, detail,
                prev_hash, event_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                actor_sub,
                account_id,
                module,
                action,
                resource_id,
                json.dumps(detail),
                prev_hash,
                event_hash,
                created_iso,
            ),
        )

    def _row_to_case(self, row: sqlite3.Row) -> Any:
        from repody_core.schemas.cases import ArtifactResponse, CaseResponse

        row_map: dict[str, Any] = dict(row)
        art_rows = [
            dict(a)
            for a in self._conn.execute(
                "SELECT * FROM artifacts WHERE case_id = ? ORDER BY created_at ASC",
                (row_map["id"],),
            ).fetchall()
        ]
        return CaseResponse(
            id=row_map["id"],
            account_id=row_map["account_id"],
            external_ref=row_map["external_ref"],
            input_payload=json.loads(row_map["input_payload"]),
            status=row_map["status"],
            created_by=row_map["created_by"],
            created_at=datetime.fromisoformat(row_map["created_at"]),
            updated_at=datetime.fromisoformat(row_map["updated_at"]),
            artifacts=[
                ArtifactResponse(
                    id=a["id"],
                    case_id=a["case_id"],
                    module=a["module"],
                    kind=a["kind"],
                    storage_key=a["storage_key"],
                    sha256=a["sha256"],
                    mime_type=a["mime_type"],
                    byte_size=int(a["byte_size"]),
                    created_at=datetime.fromisoformat(a["created_at"]),
                )
                for a in art_rows
            ],
        )

    def _row_to_approval(self, row: sqlite3.Row) -> Any:
        from repody_core.schemas.approvals import ApprovalTaskResponse, FieldOverrideResponse

        row_map: dict[str, Any] = dict(row)
        ov_rows = [
            dict(ov)
            for ov in self._conn.execute(
                "SELECT * FROM field_overrides WHERE approval_task_id = ? ORDER BY created_at ASC, id ASC",
                (row_map["id"],),
            ).fetchall()
        ]
        return ApprovalTaskResponse(
            id=row_map["id"],
            case_id=row_map["case_id"],
            stage_name=row_map["stage_name"],
            status=row_map["status"],
            payload_snapshot=json.loads(row_map["payload_snapshot"]),
            payload_sha256=row_map["payload_sha256"],
            maker_sub=row_map["maker_sub"],
            maker_note=row_map["maker_note"],
            maker_decided_at=_dt(row_map["maker_decided_at"]),
            checker_sub=row_map["checker_sub"],
            checker_note=row_map["checker_note"],
            checker_decided_at=_dt(row_map["checker_decided_at"]),
            created_at=datetime.fromisoformat(row_map["created_at"]),
            updated_at=datetime.fromisoformat(row_map["updated_at"]),
            overrides=[
                FieldOverrideResponse(
                    id=ov["id"],
                    case_id=ov["case_id"],
                    approval_task_id=ov["approval_task_id"],
                    field_path=ov["field_path"],
                    before_value=json.loads(ov["before_value"])
                    if ov["before_value"] is not None
                    else None,
                    after_value=json.loads(ov["after_value"])
                    if ov["after_value"] is not None
                    else None,
                    actor_sub=ov["actor_sub"],
                    reason=ov["reason"],
                    created_at=datetime.fromisoformat(ov["created_at"]),
                )
                for ov in ov_rows
            ],
        )

    async def create_case(self, *, case_id: str, actor_sub: str, request: Any) -> Any:
        def _op() -> Any:
            now = datetime.now(UTC).isoformat()
            with self._lock, self._conn:
                self._conn.execute(
                    """
                    INSERT INTO cases (
                        id, account_id, external_ref, input_payload, status,
                        created_by, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        case_id,
                        request.account_id,
                        request.external_ref,
                        json.dumps(request.input_payload),
                        "open",
                        actor_sub,
                        now,
                        now,
                    ),
                )
                for item in request.artifacts:
                    self._conn.execute(
                        """
                        INSERT INTO artifacts (
                            id, case_id, module, kind, storage_key, sha256,
                            mime_type, byte_size, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            new_id("art"),
                            case_id,
                            item.module,
                            item.kind,
                            item.storage_key,
                            item.sha256,
                            item.mime_type,
                            item.byte_size,
                            now,
                        ),
                    )
                self._append_audit_locked(
                    actor_sub=actor_sub,
                    account_id=request.account_id,
                    module="core",
                    action="case.created",
                    resource_id=case_id,
                    detail={"artifact_count": len(request.artifacts)},
                )
                row = self._conn.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
                return self._row_to_case(row)

        return await asyncio.to_thread(_op)

    async def get_case(self, case_id: str, *, account: str | None) -> Any:
        def _op() -> Any:
            with self._lock:
                if account is not None:
                    row = self._conn.execute(
                        "SELECT * FROM cases WHERE id = ? AND account_id = ?",
                        (case_id, account),
                    ).fetchone()
                else:
                    row = self._conn.execute(
                        "SELECT * FROM cases WHERE id = ?", (case_id,)
                    ).fetchone()
                return self._row_to_case(row) if row else None

        return await asyncio.to_thread(_op)

    async def list_cases(
        self,
        *,
        account: str | None,
        status: str | None = None,
        q: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> Any:
        from repody_core.schemas.cases import CaseListResponse, CaseSummaryOut

        def _op() -> Any:
            pattern = f"%{q.lower()}%" if q else None
            params: list[Any] = [account, account, status, status, pattern, pattern, pattern]
            with self._lock:
                total = int(
                    self._conn.execute(
                        """
                        SELECT COUNT(*) FROM cases
                        WHERE (? IS NULL OR account_id = ?)
                          AND (? IS NULL OR status = ?)
                          AND (? IS NULL OR LOWER(id) LIKE ? OR LOWER(COALESCE(external_ref, '')) LIKE ?)
                        """,
                        params,
                    ).fetchone()[0]
                )
                rows = self._conn.execute(
                    """
                    SELECT * FROM cases
                    WHERE (? IS NULL OR account_id = ?)
                      AND (? IS NULL OR status = ?)
                      AND (? IS NULL OR LOWER(id) LIKE ? OR LOWER(COALESCE(external_ref, '')) LIKE ?)
                    ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?
                    """,
                    [*params, limit, offset],
                ).fetchall()
                items: list[CaseSummaryOut] = []
                for row in rows:
                    art_cnt = int(
                        self._conn.execute(
                            "SELECT COUNT(*) FROM artifacts WHERE case_id = ?", (row["id"],)
                        ).fetchone()[0]
                    )
                    apr = self._conn.execute(
                        "SELECT id, status FROM approval_tasks WHERE case_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
                        (row["id"],),
                    ).fetchone()
                    items.append(
                        CaseSummaryOut(
                            id=row["id"],
                            account_id=row["account_id"],
                            external_ref=row["external_ref"],
                            status=row["status"],
                            created_by=row["created_by"],
                            created_at=datetime.fromisoformat(row["created_at"]),
                            updated_at=datetime.fromisoformat(row["updated_at"]),
                            artifact_count=art_cnt,
                            approval_id=apr["id"] if apr else None,
                            approval_status=apr["status"] if apr else None,
                        )
                    )
                return CaseListResponse(items=items, total=total)

        return await asyncio.to_thread(_op)

    async def create_pipeline_run(
        self,
        *,
        pipeline_id: str,
        case_id: str,
        stages: list[dict[str, Any]],
        actor_sub: str,
        account_id: str | None,
        dispatch_input: Any,  # noqa: ARG002
    ) -> Any:
        from repody_core.schemas.pipelines import PipelineRunResponse

        def _op() -> Any:
            now = datetime.now(UTC)
            with self._lock, self._conn:
                self._conn.execute(
                    """
                    INSERT INTO pipeline_runs (id, case_id, stages, status, hatchet_run_id, created_at, finished_at)
                    VALUES (?, ?, ?, ?, NULL, ?, NULL)
                    """,
                    (pipeline_id, case_id, json.dumps(stages), "queued", now.isoformat()),
                )
                self._append_audit_locked(
                    actor_sub=actor_sub,
                    account_id=account_id,
                    module="core",
                    action="pipeline.started",
                    resource_id=pipeline_id,
                    detail={"case_id": case_id, "stage_count": len(stages)},
                )
            return PipelineRunResponse(
                id=pipeline_id,
                case_id=case_id,
                stages=stages,
                status="queued",
                hatchet_run_id=None,
                created_at=now,
                finished_at=None,
            )

        return await asyncio.to_thread(_op)

    async def set_pipeline_hatchet_run(self, *, pipeline_id: str, hatchet_run_id: str) -> Any:
        from repody_core.schemas.errors import NotFoundError
        from repody_core.schemas.pipelines import PipelineRunResponse

        def _op() -> Any:
            with self._lock, self._conn:
                row = self._conn.execute(
                    "SELECT * FROM pipeline_runs WHERE id = ?", (pipeline_id,)
                ).fetchone()
                if row is None:
                    raise NotFoundError(f"Pipeline {pipeline_id} was not found.")
                self._conn.execute(
                    "UPDATE pipeline_runs SET hatchet_run_id = ? WHERE id = ?",
                    (hatchet_run_id, pipeline_id),
                )
                return PipelineRunResponse(
                    id=row["id"],
                    case_id=row["case_id"],
                    stages=json.loads(row["stages"]),
                    status=row["status"],
                    hatchet_run_id=hatchet_run_id,
                    created_at=datetime.fromisoformat(row["created_at"]),
                    finished_at=_dt(row["finished_at"]),
                )

        return await asyncio.to_thread(_op)

    async def get_pipeline_run(self, pipeline_id: str, *, account: str | None) -> Any:
        from repody_core.schemas.pipelines import PipelineRunResponse

        def _op() -> Any:
            with self._lock:
                if account is not None:
                    row = self._conn.execute(
                        """
                        SELECT p.* FROM pipeline_runs p
                        JOIN cases c ON c.id = p.case_id
                        WHERE p.id = ? AND c.account_id = ?
                        """,
                        (pipeline_id, account),
                    ).fetchone()
                else:
                    row = self._conn.execute(
                        "SELECT * FROM pipeline_runs WHERE id = ?", (pipeline_id,)
                    ).fetchone()
                if row is None:
                    return None
                return PipelineRunResponse(
                    id=row["id"],
                    case_id=row["case_id"],
                    stages=json.loads(row["stages"]),
                    status=row["status"],
                    hatchet_run_id=row["hatchet_run_id"],
                    created_at=datetime.fromisoformat(row["created_at"]),
                    finished_at=_dt(row["finished_at"]),
                )

        return await asyncio.to_thread(_op)

    async def create_approval(
        self,
        *,
        approval_id: str,
        case_id: str,
        stage_name: str,
        payload_snapshot: dict[str, Any],
        payload_sha256: str,
        actor_sub: str,
        account_id: str | None,
    ) -> Any:
        def _op() -> Any:
            now = datetime.now(UTC).isoformat()
            with self._lock, self._conn:
                self._conn.execute(
                    """
                    INSERT INTO approval_tasks (
                        id, case_id, stage_name, status, payload_snapshot, payload_sha256,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        approval_id,
                        case_id,
                        stage_name,
                        "waiting_maker",
                        json.dumps(payload_snapshot),
                        payload_sha256,
                        now,
                        now,
                    ),
                )
                self._append_audit_locked(
                    actor_sub=actor_sub,
                    account_id=account_id,
                    module="core",
                    action="approval.created",
                    resource_id=approval_id,
                    detail={"case_id": case_id, "payload_sha256": payload_sha256},
                )
                row = self._conn.execute(_SELECT_APPROVAL_BY_ID, (approval_id,)).fetchone()
                return self._row_to_approval(row)

        return await asyncio.to_thread(_op)

    async def get_approval(self, approval_id: str) -> Any:
        def _op() -> Any:
            with self._lock:
                row = self._conn.execute(_SELECT_APPROVAL_BY_ID, (approval_id,)).fetchone()
                return self._row_to_approval(row) if row else None

        return await asyncio.to_thread(_op)

    async def list_approvals(
        self,
        *,
        account: str | None,
        status: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> Any:
        from repody_core.schemas.approvals import ApprovalListResponse

        def _op() -> Any:
            params: list[Any] = [account, account, status, status]
            with self._lock:
                total = int(
                    self._conn.execute(
                        """
                        SELECT COUNT(*) FROM approval_tasks a
                        LEFT JOIN cases c ON c.id = a.case_id
                        WHERE (? IS NULL OR c.account_id = ?)
                          AND (? IS NULL OR a.status = ?)
                        """,
                        params,
                    ).fetchone()[0]
                )
                rows = self._conn.execute(
                    """
                    SELECT a.* FROM approval_tasks a
                    LEFT JOIN cases c ON c.id = a.case_id
                    WHERE (? IS NULL OR c.account_id = ?)
                      AND (? IS NULL OR a.status = ?)
                    ORDER BY a.created_at DESC, a.id DESC LIMIT ? OFFSET ?
                    """,
                    [*params, limit, offset],
                ).fetchall()
                return ApprovalListResponse(
                    items=[self._row_to_approval(r) for r in rows], total=total
                )

        return await asyncio.to_thread(_op)

    async def apply_maker_review(
        self,
        *,
        approval_id: str,
        expected_updated_at: datetime,  # noqa: ARG002
        maker_sub: str,
        next_status: str,
        case_status: str,
        updated_snapshot: dict[str, Any],
        payload_sha256: str,
        overrides: list[tuple[Any, Any]],
        note: str,
        account_id: str | None,
    ) -> Any:
        from repody_core.schemas.errors import NotFoundError

        def _op() -> Any:
            now = datetime.now(UTC).isoformat()
            with self._lock, self._conn:
                row = self._conn.execute(_SELECT_APPROVAL_BY_ID, (approval_id,)).fetchone()
                if row is None:
                    raise NotFoundError(f"Approval {approval_id} was not found.")
                case_id = row["case_id"]
                self._conn.execute(
                    """
                    UPDATE approval_tasks
                    SET status = ?, payload_snapshot = ?, payload_sha256 = ?,
                        maker_sub = ?, maker_note = ?, maker_decided_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        next_status,
                        json.dumps(updated_snapshot),
                        payload_sha256,
                        maker_sub,
                        note,
                        now,
                        now,
                        approval_id,
                    ),
                )
                self._conn.execute(
                    "UPDATE cases SET status = ?, updated_at = ? WHERE id = ?",
                    (case_status, now, case_id),
                )
                for item, before_val in overrides:
                    self._conn.execute(
                        """
                        INSERT INTO field_overrides (
                            id, case_id, approval_task_id, field_path, before_value,
                            after_value, actor_sub, reason, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            new_id("ov"),
                            case_id,
                            approval_id,
                            item.field_path,
                            json.dumps(before_val),
                            json.dumps(item.after_value),
                            maker_sub,
                            item.reason,
                            now,
                        ),
                    )
                self._append_audit_locked(
                    actor_sub=maker_sub,
                    account_id=account_id,
                    module="core",
                    action="approval.maker_submitted",
                    resource_id=approval_id,
                    detail={
                        "case_id": case_id,
                        "override_count": len(overrides),
                        "payload_sha256": payload_sha256,
                    },
                )
                updated = self._conn.execute(_SELECT_APPROVAL_BY_ID, (approval_id,)).fetchone()
                return self._row_to_approval(updated)

        return await asyncio.to_thread(_op)

    async def apply_checker_decision(
        self,
        *,
        approval_id: str,
        expected_updated_at: datetime,  # noqa: ARG002
        checker_sub: str,
        decision: FourEyesDecision,
        next_status: str,
        case_status: str,
        note: str,
        account_id: str | None,
    ) -> Any:
        from repody_core.schemas.errors import FourEyesViolationError, NotFoundError

        def _op() -> Any:
            now = datetime.now(UTC).isoformat()
            with self._lock:
                try:
                    with self._conn:
                        row = self._conn.execute(_SELECT_APPROVAL_BY_ID, (approval_id,)).fetchone()
                        if row is None:
                            raise NotFoundError(f"Approval {approval_id} was not found.")
                        case_id = row["case_id"]
                        self._conn.execute(
                            """
                            UPDATE approval_tasks
                            SET status = ?, checker_sub = ?, checker_note = ?,
                                checker_decided_at = ?, updated_at = ?
                            WHERE id = ?
                            """,
                            (next_status, checker_sub, note, now, now, approval_id),
                        )
                        self._conn.execute(
                            "UPDATE cases SET status = ?, updated_at = ? WHERE id = ?",
                            (case_status, now, case_id),
                        )
                        self._append_audit_locked(
                            actor_sub=checker_sub,
                            account_id=account_id,
                            module="core",
                            action="approval.checker_decided",
                            resource_id=approval_id,
                            detail={
                                "case_id": case_id,
                                "decision": decision,
                                "payload_sha256": row["payload_sha256"],
                            },
                        )
                except sqlite3.IntegrityError as exc:
                    if "four_eyes_distinct_actors" in str(exc):
                        raise FourEyesViolationError() from exc
                    raise
                updated = self._conn.execute(_SELECT_APPROVAL_BY_ID, (approval_id,)).fetchone()
                return self._row_to_approval(updated)

        return await asyncio.to_thread(_op)

    async def list_audit_events(
        self,
        *,
        account_id: str | None = None,
        case_id: str | None = None,
        limit: int = 200,
    ) -> list[Any]:
        from repody_core.schemas.audit import AuditEventResponse

        def _op() -> list[Any]:
            with self._lock:
                if account_id is not None:
                    rows = self._conn.execute(
                        "SELECT * FROM audit_events WHERE account_id = ? ORDER BY seq ASC",
                        (account_id,),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        "SELECT * FROM audit_events ORDER BY seq ASC"
                    ).fetchall()
                result: list[AuditEventResponse] = []
                for row in rows:
                    detail = json.loads(row["detail"])
                    if case_id is not None and (
                        row["resource_id"] != case_id and detail.get("case_id") != case_id
                    ):
                        continue
                    result.append(
                        AuditEventResponse(
                            seq=int(row["seq"]),
                            id=row["id"],
                            actor_sub=row["actor_sub"],
                            account_id=row["account_id"],
                            module=row["module"],
                            action=row["action"],
                            resource_id=row["resource_id"],
                            detail=detail,
                            prev_hash=row["prev_hash"],
                            event_hash=row["event_hash"],
                            created_at=datetime.fromisoformat(row["created_at"]),
                        )
                    )
                    if len(result) >= limit:
                        break
                return result

        return await asyncio.to_thread(_op)

    async def get_platform_counts(self, *, account: str | None) -> Any:
        from repody_core.schemas.audit import PlatformCounts

        def _op() -> Any:
            with self._lock:
                if account is not None:
                    total_cases = int(
                        self._conn.execute(
                            "SELECT COUNT(*) FROM cases WHERE account_id = ?", (account,)
                        ).fetchone()[0]
                    )
                    apr_rows = self._conn.execute(
                        """
                        SELECT a.status, COUNT(*) FROM approval_tasks a
                        JOIN cases c ON c.id = a.case_id
                        WHERE c.account_id = ?
                        GROUP BY a.status
                        """,
                        (account,),
                    ).fetchall()
                    audit_total = int(
                        self._conn.execute(
                            "SELECT COUNT(*) FROM audit_events WHERE account_id = ?", (account,)
                        ).fetchone()[0]
                    )
                else:
                    total_cases = int(
                        self._conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
                    )
                    apr_rows = self._conn.execute(
                        "SELECT status, COUNT(*) FROM approval_tasks GROUP BY status"
                    ).fetchall()
                    audit_total = int(
                        self._conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
                    )
                by_status = {str(r[0]): int(r[1]) for r in apr_rows}
                return PlatformCounts(
                    total_cases=total_cases,
                    pending_maker=by_status.get("waiting_maker", 0),
                    waiting_checker=by_status.get("waiting_checker", 0),
                    approved=by_status.get("approved", 0),
                    rejected=by_status.get("rejected", 0),
                    returned_to_maker=by_status.get("returned_to_maker", 0),
                    audit_events_total=audit_total,
                )

        return await asyncio.to_thread(_op)


class InMemoryArtifactStorage:
    """In-memory ``ArtifactStorage`` holding forensic evidence PNGs for ephemeral E2E runs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._blobs: dict[str, bytes] = {}

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        del content_type
        with self._lock:
            self._blobs[key] = data
        await asyncio.sleep(0)

    async def get_bytes(self, key: str, *, bucket: str | None = None) -> bytes:  # noqa: ARG002
        await asyncio.sleep(0)
        with self._lock:
            if key not in self._blobs:
                raise FileNotFoundError(key)
            return self._blobs[key]


class SqliteFraudStore:
    """In-memory SQLite ``FraudStore`` with perceptual pHash Hamming similarity search."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS fraud_analyses (
                    id TEXT PRIMARY KEY,
                    case_id TEXT,
                    account_id TEXT,
                    mode TEXT NOT NULL,
                    risk_score INTEGER NOT NULL,
                    severity TEXT NOT NULL,
                    short_circuit_recommended INTEGER NOT NULL,
                    requires_four_eyes INTEGER NOT NULL,
                    explanation TEXT,
                    generated_artifacts TEXT NOT NULL,
                    source_filenames TEXT NOT NULL,
                    document_type TEXT NOT NULL DEFAULT 'generic',
                    policy_version TEXT,
                    decision_band TEXT,
                    score_breakdown TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS fraud_findings (
                    id TEXT PRIMARY KEY,
                    analysis_id TEXT NOT NULL REFERENCES fraud_analyses(id) ON DELETE CASCADE,
                    detector TEXT NOT NULL,
                    tier INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    title TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    page INTEGER,
                    bbox TEXT,
                    evidence_artifact_id TEXT,
                    signal_class TEXT NOT NULL DEFAULT 'corroborating',
                    signal_family TEXT NOT NULL DEFAULT 'general',
                    confidence REAL NOT NULL DEFAULT 0.8,
                    field_path TEXT,
                    evidence_data TEXT
                );
                CREATE TABLE IF NOT EXISTS document_fingerprints (
                    id TEXT PRIMARY KEY,
                    analysis_id TEXT NOT NULL REFERENCES fraud_analyses(id) ON DELETE CASCADE,
                    case_id TEXT,
                    account_id TEXT,
                    page INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    phash_bits TEXT NOT NULL,
                    dhash_bits TEXT NOT NULL,
                    pdq_bits TEXT,
                    object_graph_hash TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS fraud_policies (
                    id TEXT PRIMARY KEY,
                    account_id TEXT,
                    document_type TEXT NOT NULL,
                    config_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    async def ping(self) -> bool:
        def _op() -> bool:
            with self._lock:
                return bool(self._conn.execute("SELECT 1").fetchone())

        return await asyncio.to_thread(_op)

    async def get_policy(
        self,
        *,
        account_id: str | None,
        document_type: str,
    ) -> Any:
        from repody_fraud.schemas.policy import (
            FraudPolicy,
            get_default_policy,
            resolve_document_type,
        )

        resolved = resolve_document_type(document_type)
        default_policy = get_default_policy(resolved)

        def _op() -> Any:
            with self._lock:
                row = None
                if account_id is not None:
                    row = self._conn.execute(
                        "SELECT config_json FROM fraud_policies WHERE account_id = ? AND document_type = ? ORDER BY updated_at DESC LIMIT 1",
                        (account_id, resolved),
                    ).fetchone()
                if row is None:
                    row = self._conn.execute(
                        "SELECT config_json FROM fraud_policies WHERE account_id IS NULL AND document_type = ? ORDER BY updated_at DESC LIMIT 1",
                        (resolved,),
                    ).fetchone()
            if row is None:
                return default_policy
            loaded = json.loads(row["config_json"])
            if not isinstance(loaded, dict):
                return default_policy
            return FraudPolicy.model_validate(
                {**default_policy.model_dump(), **loaded, "document_type": resolved}
            )

        return await asyncio.to_thread(_op)

    def _row_to_analysis(self, row: sqlite3.Row) -> Any:
        from repody_fraud.schemas.analyses import AnalysisResponse
        from repody_fraud.schemas.policy import ScoreBreakdown, resolve_document_type

        row_map: dict[str, Any] = dict(row)
        finding_rows = [
            dict(f)
            for f in self._conn.execute(
                "SELECT * FROM fraud_findings WHERE analysis_id = ?", (row_map["id"],)
            ).fetchall()
        ]
        raw_bd = json.loads(row_map["score_breakdown"]) if row_map.get("score_breakdown") else None
        return AnalysisResponse(
            id=row_map["id"],
            case_id=row_map["case_id"],
            account_id=row_map["account_id"],
            mode=row_map["mode"],
            risk_score=int(row_map["risk_score"]),
            severity=row_map["severity"],
            short_circuit_recommended=bool(row_map["short_circuit_recommended"]),
            requires_four_eyes=bool(row_map["requires_four_eyes"]),
            findings=[
                FraudFinding(
                    detector=f["detector"],
                    tier=int(f["tier"]),  # type: ignore[arg-type]
                    code=f["code"],
                    severity=f["severity"],
                    title=f["title"],
                    detail=f["detail"],
                    page=int(f["page"]) if f["page"] is not None else None,
                    bbox=tuple(json.loads(f["bbox"])) if f["bbox"] else None,  # type: ignore[arg-type]
                    evidence_artifact_id=f["evidence_artifact_id"],
                    signal_class=f.get("signal_class") or "corroborating",
                    signal_family=f.get("signal_family") or "general",
                    confidence=float(f["confidence"]) if f.get("confidence") is not None else 0.8,
                    field_path=f.get("field_path"),
                    evidence_data=(
                        json.loads(f["evidence_data"]) if f.get("evidence_data") else None
                    ),
                )
                for f in finding_rows
            ],
            generated_artifacts=[
                ArtifactRef.model_validate(item)
                for item in json.loads(row_map["generated_artifacts"])
            ],
            source_filenames=json.loads(row_map["source_filenames"]),
            explanation=row_map["explanation"],
            document_type=resolve_document_type(row_map.get("document_type")),
            policy_version=row_map.get("policy_version"),
            decision_band=row_map.get("decision_band"),
            score_breakdown=ScoreBreakdown.model_validate(raw_bd) if raw_bd else None,
            created_at=datetime.fromisoformat(row_map["created_at"]),
        )

    def _insert_findings_locked(self, analysis_id: str, findings: list[FraudFinding]) -> None:
        for item in findings:
            bbox_json = json.dumps(list(item.bbox)) if item.bbox else None
            ev_json = json.dumps(item.evidence_data) if item.evidence_data is not None else None
            self._conn.execute(
                """
                INSERT INTO fraud_findings (
                    id, analysis_id, detector, tier, code, severity,
                    title, detail, page, bbox, evidence_artifact_id,
                    signal_class, signal_family, confidence, field_path, evidence_data
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id("ff"),
                    analysis_id,
                    item.detector,
                    item.tier,
                    item.code,
                    item.severity,
                    item.title,
                    item.detail,
                    item.page,
                    bbox_json,
                    item.evidence_artifact_id,
                    item.signal_class,
                    item.signal_family,
                    float(item.confidence),
                    item.field_path,
                    ev_json,
                ),
            )

    @staticmethod
    def _unpack_breakdown(score_breakdown: Any) -> tuple[str, str | None, str | None, str | None]:
        if score_breakdown is None:
            return "generic", None, None, None
        return (
            score_breakdown.document_type,
            score_breakdown.policy_version,
            score_breakdown.decision_band,
            json.dumps(score_breakdown.model_dump(mode="json")),
        )

    async def save_analysis(
        self,
        *,
        analysis_id: str,
        case_id: str | None,
        account_id: str | None,
        mode: str,
        risk_score: int,
        severity: FraudSeverity,
        short_circuit_recommended: bool,
        requires_four_eyes: bool,
        findings: list[FraudFinding],
        generated_artifacts: list[ArtifactRef],
        source_filenames: list[str] | None = None,
        explanation: str | None,
        score_breakdown: Any = None,
        fingerprint_batches: list[tuple[str, list[Any]]] | None = None,
    ) -> Any:
        def _op() -> Any:
            now = datetime.now(UTC).isoformat()
            doc_type, pol_ver, dec_band, bd_json = self._unpack_breakdown(score_breakdown)
            with self._lock, self._conn:
                self._conn.execute(
                    """
                    INSERT INTO fraud_analyses (
                        id, case_id, account_id, mode, risk_score, severity,
                        short_circuit_recommended, requires_four_eyes, explanation,
                        generated_artifacts, source_filenames, document_type,
                        policy_version, decision_band, score_breakdown, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        analysis_id,
                        case_id,
                        account_id,
                        mode,
                        risk_score,
                        severity,
                        int(short_circuit_recommended),
                        int(requires_four_eyes),
                        explanation,
                        json.dumps([a.model_dump(mode="json") for a in generated_artifacts]),
                        json.dumps(list(source_filenames or [])),
                        doc_type,
                        pol_ver,
                        dec_band,
                        bd_json,
                        now,
                    ),
                )
                self._insert_findings_locked(analysis_id, findings)
                row = self._conn.execute(
                    "SELECT * FROM fraud_analyses WHERE id = ?", (analysis_id,)
                ).fetchone()
                return self._row_to_analysis(row)

        response = await asyncio.to_thread(_op)
        for sha256, fingerprints in fingerprint_batches or []:
            await self._add_fingerprints(
                analysis_id=analysis_id,
                case_id=case_id,
                account_id=account_id,
                sha256=sha256,
                fingerprints=fingerprints,
            )
        return response

    async def get_analysis(self, analysis_id: str, *, account: str | None) -> Any:
        def _op() -> Any:
            with self._lock:
                if account is not None:
                    row = self._conn.execute(
                        "SELECT * FROM fraud_analyses WHERE id = ? AND account_id = ?",
                        (analysis_id, account),
                    ).fetchone()
                else:
                    row = self._conn.execute(
                        "SELECT * FROM fraud_analyses WHERE id = ?", (analysis_id,)
                    ).fetchone()
                return self._row_to_analysis(row) if row else None

        return await asyncio.to_thread(_op)

    def _row_to_summary_locked(self, row: sqlite3.Row) -> Any:
        from repody_fraud.schemas.analyses import FraudAnalysisSummary
        from repody_fraud.schemas.policy import ScoreBreakdown, resolve_document_type

        row_map: dict[str, Any] = dict(row)
        fcnt = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM fraud_findings WHERE analysis_id = ?",
                (row_map["id"],),
            ).fetchone()[0]
        )
        raw_bd = json.loads(row_map["score_breakdown"]) if row_map["score_breakdown"] else None
        return FraudAnalysisSummary(
            id=row_map["id"],
            case_id=row_map["case_id"],
            mode=row_map["mode"],
            created_at=datetime.fromisoformat(row_map["created_at"]),
            source_filenames=json.loads(row_map["source_filenames"]),
            risk_score=int(row_map["risk_score"]),
            severity=row_map["severity"],
            findings_count=fcnt,
            short_circuit_recommended=bool(row_map["short_circuit_recommended"]),
            requires_four_eyes=bool(row_map["requires_four_eyes"]),
            artifact_count=len(json.loads(row_map["generated_artifacts"])),
            document_type=resolve_document_type(row_map["document_type"]),
            policy_version=row_map["policy_version"],
            decision_band=row_map["decision_band"],
            score_breakdown=ScoreBreakdown.model_validate(raw_bd) if raw_bd else None,
        )

    async def list_analyses(
        self,
        *,
        account: str | None,
        severity: FraudSeverity | None = None,
        q: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> Any:
        from repody_fraud.schemas.analyses import SEVERITY_KEYS, FraudAnalysisListResponse

        def _op() -> Any:
            pattern = f"%{q.lower()}%" if q else None
            params: list[Any] = [account, account, pattern, pattern, pattern, pattern]
            with self._lock:
                all_rows = self._conn.execute(
                    """
                    SELECT * FROM fraud_analyses
                    WHERE (? IS NULL OR account_id = ?)
                      AND (? IS NULL OR LOWER(id) LIKE ? OR LOWER(COALESCE(case_id, '')) LIKE ? OR LOWER(source_filenames) LIKE ?)
                    ORDER BY created_at DESC, id DESC
                    """,
                    params,
                ).fetchall()
                counts: dict[FraudSeverity, int] = dict.fromkeys(SEVERITY_KEYS, 0)
                four_eyes_count = sum(1 for r in all_rows if r["requires_four_eyes"])
                for r in all_rows:
                    if r["severity"] in counts:
                        counts[r["severity"]] += 1
                filtered = [r for r in all_rows if severity is None or r["severity"] == severity]
                items = [self._row_to_summary_locked(r) for r in filtered[offset : offset + limit]]
                return FraudAnalysisListResponse(
                    items=items,
                    total=len(filtered),
                    counts_by_severity=counts,
                    requires_four_eyes_count=four_eyes_count,
                )

        return await asyncio.to_thread(_op)

    async def _add_fingerprints(
        self,
        *,
        analysis_id: str,
        case_id: str | None,
        account_id: str | None,
        sha256: str,
        fingerprints: list[Any],
    ) -> None:
        def _op() -> None:
            now = datetime.now(UTC).isoformat()
            with self._lock, self._conn:
                for fp in fingerprints:
                    self._conn.execute(
                        """
                        INSERT INTO document_fingerprints (
                            id, analysis_id, case_id, account_id, page, sha256,
                            phash_bits, dhash_bits, pdq_bits, object_graph_hash, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            new_id("fp"),
                            analysis_id,
                            case_id,
                            account_id,
                            fp.page,
                            sha256,
                            fp.phash_bits,
                            fp.dhash_bits,
                            getattr(fp, "pdq_bits", None),
                            getattr(fp, "object_graph_hash", None),
                            now,
                        ),
                    )

        await asyncio.to_thread(_op)

    @staticmethod
    def _match_fingerprint_row(
        row: sqlite3.Row,
        *,
        phash_bits: str,
        max_distance: int,
        pdq_bits: str | None,
        object_graph_hash: str | None,
    ) -> Any:
        from repody_fraud.detectors.fingerprint import hamming_distance
        from repody_fraud.schemas.analyses import FingerprintMatch

        row_map: dict[str, Any] = dict(row)
        dist = hamming_distance(row_map["phash_bits"], phash_bits)
        prior_pdq = row_map["pdq_bits"]
        pdq_dist = (
            hamming_distance(prior_pdq, pdq_bits)
            if pdq_bits and prior_pdq and len(pdq_bits) == len(prior_pdq)
            else None
        )
        if dist > max_distance and (pdq_dist is None or pdq_dist > 31):
            return None
        return FingerprintMatch(
            fingerprint_id=row_map["id"],
            prior_analysis_id=row_map["analysis_id"],
            prior_case_id=row_map["case_id"],
            page=int(row_map["page"]),
            hamming_distance=dist,
            prior_sha256=row_map["sha256"],
            pdq_hamming_distance=pdq_dist,
            object_graph_match=bool(
                object_graph_hash and row_map["object_graph_hash"] == object_graph_hash
            ),
        )

    async def find_similar_fingerprints(
        self,
        *,
        phash_bits: str,
        account: str | None,
        max_distance: int,
        exclude_case_id: str | None,
        pdq_bits: str | None = None,
        object_graph_hash: str | None = None,
    ) -> list[Any]:
        def _op() -> list[Any]:
            with self._lock:
                rows = self._conn.execute("SELECT * FROM document_fingerprints").fetchall()
            matches: list[Any] = []
            for row in rows:
                if account is not None and row["account_id"] != account:
                    continue
                if exclude_case_id is not None and row["case_id"] == exclude_case_id:
                    continue
                hit = self._match_fingerprint_row(
                    row,
                    phash_bits=phash_bits,
                    max_distance=max_distance,
                    pdq_bits=pdq_bits,
                    object_graph_hash=object_graph_hash,
                )
                if hit is not None:
                    matches.append(hit)
            matches.sort(key=lambda m: m.hamming_distance)
            return matches[:5]

        return await asyncio.to_thread(_op)


def _configure_ephemeral_license(modules: tuple[ModuleId, ...]) -> None:
    key = Ed25519PrivateKey.generate()
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = (
        key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    now = datetime.now(UTC)
    token = sign_license_token(
        LicenseClaims(
            customer_id="e2e-bank",
            modules=modules,
            issued_at=now - timedelta(hours=1),
            expires_at=now + timedelta(days=30),
        ),
        private_pem,
    )
    os.environ["REPODY_CORE_LICENSE_TOKEN"] = token
    os.environ["REPODY_CORE_LICENSE_PUBLIC_KEY_PEM"] = public_pem


def run_core(port: int, modules: tuple[ModuleId, ...]) -> None:
    os.environ["REPODY_CORE_OIDC_ENABLED"] = "false"
    os.environ["REPODY_CORE_HATCHET_ENABLED"] = "false"
    _configure_ephemeral_license(modules)

    from repody_core.api import deps
    from repody_core.infra import db
    from repody_core.main import create_app

    store = SqliteCoreStore()

    class _PingSession:
        async def execute(self, _stmt: Any) -> Any:
            await asyncio.to_thread(store.ping_sync)
            return None

    @asynccontextmanager
    async def _session_cm():
        await asyncio.sleep(0)
        yield _PingSession()

    db.get_engine = _NoopEngine  # type: ignore[assignment]
    db.get_session_factory = lambda: _session_cm  # type: ignore[assignment]

    app = create_app()
    app.dependency_overrides[deps.get_store] = lambda: store
    app.dependency_overrides[deps.get_dispatcher] = deps.HatchetEventPublisher
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def run_fraud(port: int) -> None:
    os.environ["FRAUD_OIDC_ENABLED"] = "false"
    os.environ["FRAUD_HATCHET_ENABLED"] = "false"

    from repody_fraud.api import deps
    from repody_fraud.infra import db
    from repody_fraud.main import create_app

    store = SqliteFraudStore()
    storage = InMemoryArtifactStorage()

    db.get_engine = _NoopEngine  # type: ignore[assignment]

    app = create_app()
    app.dependency_overrides[deps.get_store] = lambda: store
    app.dependency_overrides[deps.get_storage] = lambda: storage
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run repody-core or repody-fraud with in-memory SQLite."
    )
    parser.add_argument("--service", choices=["core", "fraud"], required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--modules", type=str, default="idp,fraud")
    args = parser.parse_args()

    if args.service == "core":
        raw_mods = [m.strip() for m in args.modules.split(",") if m.strip()]
        valid = tuple(m for m in raw_mods if m in ("idp", "fraud", "operator"))
        run_core(args.port, valid or ("idp", "fraud"))  # type: ignore[arg-type]
    else:
        run_fraud(args.port)


if __name__ == "__main__":
    main()
