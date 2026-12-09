# ruff: noqa: T201 - a command-line benchmark writes its report to stdout
"""Evaluate Fraud Shield decisions through Core's Fraud scan API (ADR 002)."""

import argparse
import contextlib
import hashlib
import json
import mimetypes
import os
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import httpx
from pydantic import BaseModel, Field

Decision = Literal["auto_pass", "four_eyes_review"]
Partition = Literal["smoke", "calibration", "holdout"]
OUTCOMES = ("auto_pass", "four_eyes_review", "unscored")


class ScanJob(BaseModel):
    id: str
    status: Literal[
        "queued", "running", "waiting_approval", "done", "rejected", "failed", "cancelled"
    ]
    analysis_id: str | None = None
    error: str | None = None


class Sample(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    path: str
    label: Literal["genuine", "fraud"]
    group: str = Field(min_length=1, max_length=80)
    document_type: Literal["invoice", "bank_statement", "payslip", "identity_doc", "generic"]
    locale: str
    variant: str
    partition: Partition
    extracted_data: dict[str, Any] = Field(default_factory=dict)
    expected_codes: list[str] = Field(default_factory=list)


class Corpus(BaseModel):
    samples: list[Sample] = Field(min_length=1)

    def validate_partitions(self, root: Path) -> None:
        groups: dict[str, Partition] = {}
        digests: dict[str, Partition] = {}
        ids: set[str] = set()
        for sample in self.samples:
            if sample.id in ids:
                raise ValueError(f"Duplicate sample ID {sample.id}.")
            ids.add(sample.id)
            if groups.setdefault(sample.group, sample.partition) != sample.partition:
                raise ValueError(f"Group {sample.group} appears in more than one partition.")
            with sample_path(root, sample).open("rb") as document:
                digest = hashlib.file_digest(document, "sha256").hexdigest()
            if digests.setdefault(digest, sample.partition) != sample.partition:
                raise ValueError(f"Sample {sample.id} duplicates bytes from another partition.")


class Finding(BaseModel):
    code: str
    severity: str


class Report(BaseModel):
    decision_band: Decision
    policy_version: str | None
    risk_score: int
    findings: list[Finding] = Field(default_factory=list)


class Observation(BaseModel):
    id: str
    label: Literal["genuine", "fraud"]
    document_type: str
    locale: str
    variant: str
    decision: Decision | Literal["unscored"]
    policy_version: str | None = None
    risk_score: int | None = None
    codes: list[str] = Field(default_factory=list)
    expected_codes: list[str] = Field(default_factory=list)
    seconds: float | None = None
    error: str | None = None


class ClientCredentials(httpx.Auth):
    """An OAuth client-credentials token, fetched again when the API answers 401."""

    def __init__(self, token_url: str, client_id: str, client_secret: str) -> None:
        self._form = {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        }
        self._token_url = token_url
        self._token = self._fetch()

    def _fetch(self) -> str:
        response = httpx.post(self._token_url, data=self._form, timeout=15)
        response.raise_for_status()
        return response.json()["access_token"]

    def auth_flow(self, request: httpx.Request):
        request.headers["Authorization"] = f"Bearer {self._token}"
        response = yield request
        if response.status_code == 401:
            self._token = self._fetch()
            request.headers["Authorization"] = f"Bearer {self._token}"
            yield request


class ScanError(ValueError):
    """An API outcome that is safe to include in the benchmark report."""


def sample_path(root: Path, sample: Sample) -> Path:
    resolved_root = root.resolve()
    document = (resolved_root / sample.path).resolve()
    if not document.is_relative_to(resolved_root) or not document.is_file():
        raise ValueError(
            f"Sample {sample.id} needs a readable document inside the corpus directory."
        )
    return document


def checked(response: httpx.Response, expected: int) -> Any:
    if response.status_code != expected:
        raise ScanError(f"Expected HTTP {expected}, got {response.status_code}.")
    return response.json()


RATE_LIMIT_WAITS = 65


def scan(client: httpx.Client, root: Path, sample: Sample, run_id: str, timeout: float) -> Report:
    path = sample_path(root, sample)
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"

    def submit() -> httpx.Response:
        with path.open("rb") as document:
            return client.post(
                "scans",
                headers={"Idempotency-Key": f"{run_id}-{sample.id}"},
                data={
                    "document_type": sample.document_type,
                    "locale": sample.locale,
                    "extracted_data": json.dumps(sample.extracted_data, allow_nan=False),
                    "case_id": f"eval-{run_id}-{sample.group}",
                },
                files={"files": ("specimen" + path.suffix, document, mime)},
            )

    response = submit()
    # The account's hourly scan limit: wait for the window to move (the API sends no
    # Retry-After), up to RATE_LIMIT_WAITS minutes.
    for _ in range(RATE_LIMIT_WAITS):
        if response.status_code != 429:
            break
        # Said aloud: these waits count in the sample's seconds, which are then not scan time.
        print(f"{sample.id}: hourly scan limit reached; waiting a minute", file=sys.stderr)
        time.sleep(60)
        response = submit()
    accepted = checked(response, 202)

    job = ScanJob.model_validate(accepted)
    job_url = f"scans/{job.id}"
    deadline = time.monotonic() + timeout
    while job.status in {"queued", "running"}:
        if time.monotonic() >= deadline:
            raise TimeoutError("The initial scan report was not ready before the deadline.")
        time.sleep(0.5)
        job = ScanJob.model_validate(checked(client.get(job_url), 200))

    if job.status not in {"done", "waiting_approval"} or not job.analysis_id:
        raise ScanError(f"Scan ended with status {job.status}.")
    report = Report.model_validate(checked(client.get(f"analyses/{job.analysis_id}"), 200))
    if job.status == "waiting_approval":
        # A run waiting on a reviewer counts as running against the account's pipeline
        # concurrency, so four of them stop the account; close it, as a reviewer would.
        # Housekeeping only: the verdict is already read.
        with contextlib.suppress(httpx.HTTPError):
            client.post(client.base_url.join(f"../pipelines/{job.id}/cancel"))
    return report


def summarize(rows: list[Observation]) -> dict[str, Any]:
    counts = Counter((row.label, row.decision) for row in rows)
    table = {
        label: {decision: counts[label, decision] for decision in OUTCOMES}
        for label in ("genuine", "fraud")
    }
    genuine = table["genuine"]
    fraud = table["fraud"]
    genuine_scored = sum(genuine[decision] for decision in OUTCOMES[:-1])
    fraud_scored = sum(fraud[decision] for decision in OUTCOMES[:-1])
    reviews = genuine["four_eyes_review"] + fraud["four_eyes_review"]
    fraud_escalated = fraud["four_eyes_review"]

    def rate(count: int, total: int) -> dict[str, float | int | None]:
        return {"count": count, "total": total, "rate": count / total if total else None}

    return {
        "decisions": table,
        "scored": rate(genuine_scored + fraud_scored, len(rows)),
        "genuine_reviewed": rate(genuine["four_eyes_review"], genuine_scored),
        "fraud_missed": rate(fraud["auto_pass"], fraud_scored),
        "escalation_precision": rate(fraud_escalated, reviews),
        "four_eyes_workload": rate(reviews, genuine_scored + fraud_scored),
    }


def code_counts(rows: list[Observation]) -> dict[str, Any]:
    """How often each finding fired per label, and how often each expected code was found."""
    fired = {
        label: dict(Counter(code for row in rows if row.label == label for code in row.codes))
        for label in ("genuine", "fraud")
    }
    expected = Counter(code for row in rows for code in row.expected_codes)
    found = Counter(code for row in rows for code in row.expected_codes if code in row.codes)
    recall = {code: {"found": found[code], "expected": total} for code, total in expected.items()}
    return {"fired": fired, "expected_found": recall}


def evaluate(
    client: httpx.Client,
    corpus: Corpus,
    root: Path,
    partition: Partition,
    *,
    timeout: float,
) -> list[Observation]:
    run_id = uuid4().hex[:10]
    observations: list[Observation] = []
    for sample in corpus.samples:
        if sample.partition != partition:
            continue
        dimensions = sample.model_dump(
            include={"id", "label", "document_type", "locale", "variant", "expected_codes"}
        )
        started = time.monotonic()
        try:
            report = scan(client, root, sample, run_id, timeout)
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            # A failed check is visible in coverage. Request details and source text stay private.
            reason = str(exc) if isinstance(exc, ScanError) else type(exc).__name__
            observations.append(Observation(**dimensions, decision="unscored", error=reason))
            continue
        observations.append(
            Observation(
                **dimensions,
                decision=report.decision_band,
                policy_version=report.policy_version,
                risk_score=report.risk_score,
                codes=sorted({finding.code for finding in report.findings}),
                seconds=round(time.monotonic() - started, 2),
            )
        )
    if not observations:
        raise ValueError(f"No documents in the {partition} partition.")
    return observations


def _auth() -> httpx.Auth | None:
    """A tester token: client credentials when `REPODY_OIDC_TOKEN_URL` is set, else a fixed token."""
    if token_url := os.environ.get("REPODY_OIDC_TOKEN_URL"):
        return ClientCredentials(
            token_url,
            os.environ.get("REPODY_OIDC_CLIENT_ID", "repody-tester"),
            os.environ["REPODY_OIDC_CLIENT_SECRET"],
        )
    if token := os.environ.get("REPODY_FRAUD_BENCHMARK_TOKEN"):
        return _Bearer(token)
    return None


class _Bearer(httpx.Auth):
    def __init__(self, token: str) -> None:
        self._token = token

    def auth_flow(self, request: httpx.Request):
        request.headers["Authorization"] = f"Bearer {self._token}"
        yield request


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--api-base", default="http://127.0.0.1:3000/api/core/v1/fraud/")
    parser.add_argument("--partition", choices=["smoke", "calibration", "holdout"], required=True)
    parser.add_argument("--timeout", type=float, default=180, help="Seconds to wait for one scan")
    parser.add_argument(
        "--build", required=True, help="Commit or image tag deployed to the endpoint"
    )
    args = parser.parse_args()
    manifest = args.manifest.resolve()
    raw = manifest.read_bytes()
    corpus = Corpus.model_validate_json(raw)
    corpus.validate_partitions(manifest.parent)
    with httpx.Client(
        base_url=args.api_base.rstrip("/") + "/", timeout=45, trust_env=False, auth=_auth()
    ) as client:
        rows = evaluate(client, corpus, manifest.parent, args.partition, timeout=args.timeout)
    slices = {
        field: {
            key: summarize([row for row in rows if getattr(row, field) == key])
            for key in sorted({getattr(row, field) for row in rows})
        }
        for field in ("document_type", "locale", "variant")
    }
    output = {
        "build": args.build,
        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "partition": args.partition,
        "overall": summarize(rows),
        "codes": code_counts(rows),
        "slices": slices,
        "samples": [row.model_dump() for row in rows],
    }
    json.dump(output, sys.stdout, indent=2)
    print()
    return int(any(row.decision == "unscored" for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
