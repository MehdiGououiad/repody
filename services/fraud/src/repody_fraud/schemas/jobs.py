"""Standalone Fraud job contracts shared by the API and worker."""

from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel

JobStatus = Literal["queued", "running", "completed", "failed", "cancelled"]
ACTIVE_JOB_STATES: tuple[JobStatus, ...] = ("queued", "running")
JOB_TIMEOUT_MINUTES = 90
UPLOAD_TIMEOUT_MINUTES = 10
SCAN_EXECUTION_TIMEOUT = timedelta(minutes=10)
EVIDENCE_CLEANUP_DELAY = SCAN_EXECUTION_TIMEOUT + timedelta(minutes=10)


class ScanFile(BaseModel):
    filename: str
    mime_type: str
    sha256: str
    byte_size: int


class ScanInput(BaseModel):
    files: list[ScanFile]
    extracted_data: dict[str, Any] | None
    case_id: str | None
    document_type: str
    locale: str | None = None


class ScanTaskInput(BaseModel):
    job_id: str
    tenant_key: str


class ScanJobResponse(BaseModel):
    id: str
    status: JobStatus
    analysis_id: str | None
    error: str | None
    created_at: datetime
