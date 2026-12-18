# ruff: noqa: T201 - a script: it reports on stdout
"""The deploy's smoke test: one real Core pipeline end to end as repody-tester.

Runs inside the core-api container (Core API, Postgres 19 with RLS, SeaweedFS, Hatchet,
core-worker, and fraud-worker are all real; Modal NuExtract3 is skipped unless
SMOKE_INCLUDE_MODEL=true so routine deploys spend $0 GPU credits):

    export TESTER_CLIENT_SECRET=$(grep '^TESTER_CLIENT_SECRET=' .env | cut -d= -f2-)
    docker compose --env-file .env --env-file release.env exec -T -e TESTER_CLIENT_SECRET \\
      core-api python - < tools/smoke_test.py

It signs in with client credentials (deploy/keycloak/setup-tester-client.sh), ensures a published
one-document invoice workflow exists, uploads a generated one-page PDF invoice, runs a real Hatchet
pipeline (fraud_pre_check; plus idp_workflow when SMOKE_INCLUDE_MODEL=true), and verifies Fraud
Shield output, optional NuExtract3 extraction + credit charging, Bugsink reporting, and tenant
isolation.
"""

import asyncio
import json
import os
import sys
import time
import uuid
from urllib.parse import urlsplit

import httpx

from repody_core.bootstrap import dispose_database
from repody_core.infra.uow import SqlUnitOfWork
from repody_core.schemas.credits import CreditGrantRequest
from repody_core.settings import get_settings

API = "http://127.0.0.1:8000/v1"
WEB = "http://web:3000"  # the web app, on the stack network
ACCOUNT = "client-repody-test"
WORKFLOW_NAME = "Smoke test (automatic)"
TOP_UP_BELOW, TOP_UP = 30, 100
RUN_TIMEOUT_SECONDS = 15 * 60
DEFINITION = {
    "documents": [
        {
            "id": "doc-invoice",
            "documentType": "Invoice",
            "schema": [
                {"id": "f-number", "name": "invoice_number", "templateType": "verbatim-string"},
                {"id": "f-total", "name": "total_amount", "templateType": "number"},
            ],
        }
    ],
    "rules": [],
}


def check(ok: bool, what: str) -> None:
    print(("ok    " if ok else "FAIL  ") + what, flush=True)
    if not ok:
        sys.exit(1)


def check_error_tracking() -> None:
    """Bugsink accepts this stack's reports, from the services and through the web's tunnel.

    One fixed message, so every deploy's report lands in the same Bugsink issue. On 2026-12-08 the
    Bugsink database was recreated without its project, and every report was refused unseen.
    """
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    if not dsn:
        check(True, "error tracking not configured (no SENTRY_DSN): skipped")
        return
    parts = urlsplit(dsn)
    project_id = parts.path.strip("/")
    event_id = uuid.uuid4().hex
    # Bugsink refuses an envelope without event_id in its header (400), as the SDKs send it.
    header = {
        "event_id": event_id,
        "dsn": dsn,
        "sent_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    event = {
        "event_id": event_id,
        "message": "Deploy smoke check: error tracking accepts reports",
        "level": "info",
        "platform": "python",
        "environment": os.environ.get("REPODY_CORE_DEPLOYMENT_ENVIRONMENT")
        or os.environ.get("DEPLOYMENT_ENVIRONMENT", ""),
    }
    body = "\n".join(
        (json.dumps(header), json.dumps({"type": "event"}), json.dumps(event))
    ).encode()
    direct = httpx.post(
        f"{parts.scheme}://{parts.hostname}:{parts.port or 80}/api/{project_id}/envelope/",
        content=body,
        headers={
            "Content-Type": "application/x-sentry-envelope",
            "X-Sentry-Auth": f"Sentry sentry_version=7, sentry_key={parts.username}",
        },
        timeout=15,
    )
    check(
        direct.status_code == 200, f"Bugsink accepts the services' reports ({direct.status_code})"
    )
    tunnel = httpx.post(f"{WEB}/api/errors", content=body, timeout=15)
    check(
        tunnel.status_code == 200, f"Bugsink accepts the browser's reports ({tunnel.status_code})"
    )


class TesterAuth(httpx.Auth):
    """Client credentials, refreshing automatically when a token expires during a cold GPU start."""

    def __init__(self) -> None:
        self.value = fetch_token()

    def auth_flow(self, request: httpx.Request):
        request.headers["Authorization"] = f"Bearer {self.value}"
        response = yield request
        if response.status_code == 401:
            self.value = fetch_token()
            request.headers["Authorization"] = f"Bearer {self.value}"
            yield request


def fetch_token() -> str:
    issuer = (
        get_settings().keycloak_internal_issuer or "http://keycloak:8080/realms/repody"
    ).rstrip("/")
    response = httpx.post(
        f"{issuer}/protocol/openid-connect/token",
        data={
            "grant_type": "client_credentials",
            "client_id": "repody-tester",
            "client_secret": os.environ["TESTER_CLIENT_SECRET"],
        },
        timeout=15,
    )
    response.raise_for_status()
    return response.json()["access_token"]


def invoice_pdf() -> bytes:
    """Build a minimal valid single-page PDF 1.4 invoice using pure stdlib (zero Pillow dep)."""
    lines = [
        "ACME SARL",
        "INVOICE",
        "Invoice number: SMOKE-0042",
        "Date: 2026-11-17",
        "Total: 1250.00 EUR",
    ]
    ops = ["BT", "/F1 18 Tf", "72 740 Td", "28 TL"]
    for idx, line in enumerate(lines):
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append(f"({escaped}) Tj" if idx == 0 else f"T* ({escaped}) Tj")
    ops.append("ET")
    stream = ("\n".join(ops) + "\n").encode("ascii")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"endstream\nendobj\n"
        ),
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        buf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(buf)


async def top_up() -> None:
    async with SqlUnitOfWork(is_platform_admin=True) as store:
        usage = await store.list_credit_usage(
            account_id=ACCOUNT, include_all=False, limit=1, offset=0
        )
        available = usage[0].available if usage else 0
        if available < TOP_UP_BELOW:
            await store.grant_credits(
                CreditGrantRequest(account_id=ACCOUNT, amount=TOP_UP, note="smoke test top-up"),
                request_key=f"smoke-topup-{uuid.uuid4()}",
                actor_sub="smoke-test",
            )
            print(f"      topped up {ACCOUNT}: +{TOP_UP} credits", flush=True)
    await dispose_database()  # its connections belong to this event loop


def get_account_credits(api: httpx.Client) -> dict:
    res = api.get("/credits/usage")
    check(res.status_code == 200, f"credits usage readable ({res.status_code})")
    accounts = res.json().get("accounts") or []
    matching = [row for row in accounts if row.get("account_id") == ACCOUNT]
    check(bool(matching), f"credits usage scoped to {ACCOUNT}")
    return matching[0]


def ensure_published_workflow(api: httpx.Client) -> tuple[str, int]:
    listed = api.get("/workflows", params={"limit": 100})
    check(listed.status_code == 200, f"workflows listable ({listed.status_code})")
    for wf in listed.json():
        if wf.get("name") == WORKFLOW_NAME and wf.get("published_version"):
            return wf["id"], int(wf["published_version"])

    created = api.post("/workflows", json={"name": WORKFLOW_NAME, "definition": DEFINITION})
    check(created.status_code == 201, f"workflow created ({created.status_code})")
    wf = created.json()
    return wf["id"], asyncio.run(publish(wf["id"], wf["revision"]))


async def publish(workflow_id: str, revision: int) -> int:
    """Publish for the tester: its company has no admin who would."""
    async with SqlUnitOfWork(is_platform_admin=True) as store:
        version = await store.publish_workflow(
            workflow_id, expected_revision=revision, account=ACCOUNT, actor_sub="smoke-test"
        )
    await dispose_database()
    return version.version


def include_model() -> bool:
    """Opt in to waking Modal GPU extraction only when SMOKE_INCLUDE_MODEL=true."""
    return os.environ.get("SMOKE_INCLUDE_MODEL", "false").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def main() -> None:
    started = time.monotonic()
    with_model = include_model()
    check_error_tracking()
    api = httpx.Client(base_url=API, auth=TesterAuth(), timeout=60)

    me_res = api.get("/platform/me")
    check(me_res.status_code == 200, f"signed in ({me_res.status_code})")
    permissions = me_res.json()["permissions"]
    check(
        "case:write" in permissions and "clients:manage" not in permissions,
        "tester can run workflows and cannot manage clients",
    )

    if with_model:
        asyncio.run(top_up())
    before = get_account_credits(api)
    workflow_id, published_version = ensure_published_workflow(api)
    check(True, f"workflow ready ({workflow_id} v{published_version})")

    uploaded = api.post(
        "/cases/with-files",
        data={"case": json.dumps({"external_ref": f"smoke-{int(time.time())}"})},
        files=[("files", ("invoice.pdf", invoice_pdf(), "application/pdf"))],
    )
    check(uploaded.status_code == 201, f"case uploaded ({uploaded.status_code})")
    case = uploaded.json()
    case_id = case["id"]
    artifact_id = case["artifacts"][0]["id"]

    requested_stages: list[dict] = [
        {
            "kind": "fraud_pre_check",
            "short_circuit_on_critical": True,
            "document_type": "invoice",
        }
    ]
    if with_model:
        requested_stages.append(
            {
                "kind": "idp_workflow",
                "workflow_id": workflow_id,
                "workflow_version": published_version,
                "documents": [{"artifact_id": artifact_id, "template_id": "doc-invoice"}],
            }
        )
    else:
        check(True, "model extraction skipped (SMOKE_INCLUDE_MODEL=false: $0 Modal GPU spend)")

    queued = api.post(f"/cases/{case_id}/pipelines", json={"stages": requested_stages})
    check(queued.status_code == 202, f"pipeline queued ({queued.status_code})")
    pipeline_id = queued.json()["id"]

    deadline = time.monotonic() + RUN_TIMEOUT_SECONDS
    state: dict = {}
    while True:
        polled = api.get(f"/pipelines/{pipeline_id}")
        if polled.status_code != 200:
            check(False, f"pipeline {pipeline_id} readable ({polled.status_code})")
        state = polled.json()
        if (
            state.get("status") in ("done", "rejected", "failed", "cancelled")
            or time.monotonic() > deadline
        ):
            break
        time.sleep(5)

    check(
        state.get("status") == "done",
        f"pipeline {pipeline_id} done ({state.get('status')}: {state.get('error') or 'no error'})",
    )
    stages = {item["stage_kind"]: item for item in state.get("stage_results", [])}
    fraud_stage = stages.get("fraud_pre_check")
    check(
        fraud_stage is not None and fraud_stage.get("status") in ("completed", "passed", "warning"),
        f"fraud_pre_check completed ({fraud_stage.get('status') if fraud_stage else 'missing'})",
    )
    if with_model:
        idp_stage = stages.get("published_idp_workflow")
        check(
            idp_stage is not None and idp_stage.get("status") in ("passed", "warning", "completed"),
            f"idp_workflow completed ({idp_stage.get('status') if idp_stage else 'missing'})",
        )
        if idp_stage is None:
            sys.exit(1)
        idp_docs = (idp_stage.get("output") or {}).get("documents") or []
        check(bool(idp_docs), "idp stage produced an extraction report")
        report_id = (idp_docs[0].get("report") or {}).get("artifact_id")
        check(bool(report_id), "idp report artifact recorded")
        report_res = api.get(f"/cases/{case_id}/artifacts/{report_id}")
        check(report_res.status_code == 200, f"idp report downloadable ({report_res.status_code})")
        report = report_res.json()
        raw_fields = report.get("fields") or {}
        fields = (
            raw_fields
            if isinstance(raw_fields, dict)
            else {f.get("key") or f.get("name"): f.get("value") for f in raw_fields}
        )
        meta = report.get("meta") or {}
        print(f"      extracted {fields} in {meta.get('extractionMs')} ms", flush=True)
        check(not meta.get("error"), "extracted without error")
        check(fields.get("total_amount") is not None, "the model read total_amount")

        after = get_account_credits(api)
        charged = int(before["balance"]) - int(after["balance"])
        check(
            charged > 0 and int(after["held"]) == 0,
            f"charged {charged} credits, nothing left held",
        )
    else:
        after = get_account_credits(api)
        check(int(after["held"]) == 0, "no credits left held")

    # Tenant isolation & least-privilege checks (Postgres RLS + RBAC).
    listed_cases = api.get("/cases", params={"limit": 100})
    check(listed_cases.status_code == 200, "cases listable")
    cases = listed_cases.json().get("items") or []
    check(any(c["id"] == case_id for c in cases), "smoke case is visible in own account")
    check(all(c.get("account_id") == ACCOUNT for c in cases), "cases are own company's only")
    check(api.get("/admin/requests").status_code == 403, "admin requests refused for operator")
    check(
        api.get("/audit-events/verify").status_code == 200,
        "operator can verify its account's audit chain",
    )
    check(api.get("/cases/case-not-its-own").status_code == 404, "unknown case returns 404")

    print(f"smoke test passed in {round(time.monotonic() - started)} s", flush=True)


if __name__ == "__main__":
    main()
