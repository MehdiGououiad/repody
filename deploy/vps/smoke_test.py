# ruff: noqa: T201 - a script: it reports on stdout
"""Hosted workflow smoke test using the repody-tester service account.

Runs inside the API container (the API, Postgres, storage, the Hatchet worker and the GPU it
uses are the real ones), from the stack's directory on the server:

    export TESTER_CLIENT_SECRET=$(grep '^TESTER_CLIENT_SECRET=' .env | cut -d= -f2-)
    docker compose --env-file .env --env-file release.env exec -T -e TESTER_CLIENT_SECRET \\
      api python - < tools/smoke_test.py

For modular staging, exec in the IDP worker with ``python - --core``. The smoke checks the public
integration routes through the web container and uses Core directly for workflow setup and the
Fraud request. Each invocation submits one invoice for extraction.
"""

import argparse
import asyncio
import io
import os
import sys
import time
from collections.abc import Generator
from itertools import count
from typing import Any
from uuid import uuid4

import httpx
from PIL import Image, ImageDraw

API = "http://127.0.0.1:8000/v1"
ACCOUNT = "client-repody-test"
WORKFLOW = "wf-smoke-test"
CORE_WORKFLOW = "Repody staging smoke fixture"
TOP_UP_BELOW, TOP_UP = 30, 100
RUN_TIMEOUT_SECONDS = 15 * 60
INVOICE_TEMPLATE_ID = "doc-invoice"
TOTAL_FIELD = {"id": "f-total", "name": "total_amount", "templateType": "number"}
DEFINITION = {
    "name": "Smoke test (automatic)",
    "documents": [
        {
            "id": INVOICE_TEMPLATE_ID,
            "documentType": "Invoice",
            "schema": [
                {"id": "f-number", "name": "invoice_number", "templateType": "verbatim-string"},
                TOTAL_FIELD,
            ],
        }
    ],
    "rules": [],
}


def check(ok: bool, what: str) -> None:
    print(("ok    " if ok else "FAIL  ") + what, flush=True)
    if not ok:
        sys.exit(1)


class TesterAuth(httpx.Auth):
    """Client credentials, signing in again when a token expires (Keycloak's last 5 minutes, and
    a cold GPU start can take longer)."""

    def __init__(self) -> None:
        self.value = token()

    def sync_auth_flow(
        self, request: httpx.Request
    ) -> Generator[httpx.Request, httpx.Response, None]:
        request.headers["Authorization"] = f"Bearer {self.value}"
        response = yield request
        if response.status_code == 401:
            self.value = token()
            request.headers["Authorization"] = f"Bearer {self.value}"
            yield request


def token() -> str:
    issuer = os.getenv("TESTER_ISSUER", "http://keycloak:8080/realms/repody").rstrip("/")
    response = httpx.post(
        f"{issuer}/protocol/openid-connect/token",
        data={
            "grant_type": "client_credentials",
            "client_id": os.getenv("TESTER_CLIENT_ID", "repody-tester"),
            "client_secret": os.environ["TESTER_CLIENT_SECRET"],
        },
        timeout=15,
    )
    response.raise_for_status()
    return response.json()["access_token"]


def invoice_png() -> bytes:
    page = Image.new("RGB", (1240, 1754), "white")
    draw = ImageDraw.Draw(page)
    for y, line in enumerate(
        [
            "ACME SARL",
            "INVOICE",
            "Invoice number: SMOKE-0042",
            "Date: 2026-11-17",
            "",
            "Total: 1250.00 EUR",
        ]
    ):
        draw.text((120, 140 + y * 60), line, fill="black")
    buffer = io.BytesIO()
    page.save(buffer, format="PNG")
    return buffer.getvalue()


async def top_up() -> None:
    from repody.app import credits
    from repody.infra import db

    async with db.session_factory() as session:
        available, _held = await credits.balances(session, ACCOUNT)
        if available < TOP_UP_BELOW:
            await credits.grant(session, ACCOUNT, TOP_UP, "smoke test top-up", "smoke-test")
            await session.commit()
            print(f"      topped up {ACCOUNT}: +{TOP_UP} credits", flush=True)


def smoke_legacy() -> None:
    started = time.monotonic()
    api = httpx.Client(base_url=API, auth=TesterAuth(), timeout=60)
    me = api.get("/me").json()
    check(me.get("credits", {}).get("account") == ACCOUNT, f"signed in as {ACCOUNT}")
    check(
        "run:execute" in me["permissions"] and "clients:manage" not in me["permissions"],
        "operator, not admin",
    )

    asyncio.run(top_up())
    before = api.get("/me").json()["credits"]["balance"]

    check(api.put(f"/workflows/{WORKFLOW}", json=DEFINITION).status_code == 200, "workflow saved")
    started_run = api.post(
        f"/workflows/{WORKFLOW}/runs", files={"files": ("invoice.png", invoice_png(), "image/png")}
    )
    check(started_run.status_code == 202, f"run queued ({started_run.status_code})")
    run_id = started_run.json()["runId"]

    deadline = time.monotonic() + RUN_TIMEOUT_SECONDS
    while True:
        polled = api.get(f"/runs/{run_id}")
        if polled.status_code != 200:
            check(False, f"run {run_id} readable ({polled.status_code})")
        state = polled.json()
        if state["status"] in ("done", "failed") or time.monotonic() > deadline:
            break
        time.sleep(5)
    check(
        state["status"] == "done",
        f"run {run_id} done ({state['status']}: {state.get('error') or 'no error'})",
    )
    document = state["result"]["documents"][0]
    meta = document.get("extraction") or {}
    check(not meta.get("error"), "extracted without error")
    values = {f["key"]: f["value"] for f in document["fields"]}
    print(f"      extracted {values} in {meta.get('extractionMs')} ms", flush=True)
    check(values.get("total_amount") is not None, "the model read the total")

    after = api.get("/me").json()["credits"]
    charged = before - after["balance"]
    check(charged > 0 and after["held"] == 0, f"charged {charged} credits, nothing left held")

    # The account may have run other workflows of its own (load or accuracy tests): what it must
    # never see is a run of a workflow it cannot open, which would be another company's.
    audits = api.get("/audits", params={"limit": 200}).json()["audits"]
    visible = {w["id"] for w in api.get("/workflows").json()["workflows"]}
    check(any(a["id"] == run_id for a in audits), "its run is in its audits")
    check(all(a["workflowId"] in visible for a in audits), "its audits are its own company's only")
    check(api.get("/admin").status_code == 403, "the admin area is refused")
    check(api.get("/audits/run-not-its-own").status_code == 404, "an unknown run is not found")
    print(f"smoke test passed in {round(time.monotonic() - started)} s", flush=True)


def checked_json(response: httpx.Response, status: int) -> Any:
    check(
        response.status_code == status,
        f"{response.request.method} {response.request.url.path} ({response.status_code})",
    )
    return response.json()


def published_fixture(core: httpx.Client) -> tuple[str, int]:
    for offset in count(step=100):
        workflows = checked_json(
            core.get("/workflows", params={"limit": 100, "offset": offset, "for_new_case": True}),
            200,
        )
        fixture = next((item for item in workflows if item["name"] == CORE_WORKFLOW), None)
        if fixture is not None or len(workflows) < 100:
            break
    if fixture is None:
        invoice = {"id": INVOICE_TEMPLATE_ID, "documentType": "Invoice", "schema": [TOTAL_FIELD]}
        fixture = checked_json(
            core.post(
                "/workflows",
                json={"name": CORE_WORKFLOW, "definition": {"documents": [invoice]}},
            ),
            201,
        )
    if version := fixture["published_version"]:
        return fixture["id"], version
    published = checked_json(
        core.post(
            f"/workflows/{fixture['id']}/publish",
            json={"expected_revision": fixture["revision"]},
        ),
        200,
    )
    return fixture["id"], published["version"]


def wait_for_pipeline(
    api: httpx.Client, pipeline_id: str, *, timeout: int, allow_review: bool = False
) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = api.get(f"/pipelines/{pipeline_id}")
        if response.status_code != 200:
            check(False, f"pipeline status responds ({response.status_code})")
        state = response.json()
        if state["status"] == "done" or (allow_review and state["status"] == "waiting_approval"):
            return state
        if state["status"] not in ("queued", "running"):
            check(False, f"pipeline ended with status {state['status']}")
        time.sleep(3)
    raise SystemExit(f"Timed out waiting for pipeline {pipeline_id}.")


def account_usage(api: httpx.Client) -> dict:
    usage = checked_json(api.get("/credits/usage"), 200)
    check([row["account_id"] for row in usage["accounts"]] == [ACCOUNT], "tester tenant scope")
    return usage["accounts"][0]


def smoke_core() -> None:
    started = time.monotonic()
    auth = TesterAuth()
    with (
        httpx.Client(base_url="http://core-api:8000/v1", auth=auth, timeout=60) as core,
        httpx.Client(base_url="http://web:3000/api/core/v1", auth=auth, timeout=60) as web,
    ):
        actor = checked_json(core.get("/platform/me"), 200)
        check(
            actor["can_edit_workflows"] and not actor["can_manage_clients"], "tester is an operator"
        )
        before = account_usage(web)
        workflow_id, version = published_fixture(core)
        submission = web.post(
            f"/workflows/{workflow_id}/runs",
            data={"documents": INVOICE_TEMPLATE_ID, "workflow_version": str(version)},
            files={"files": ("invoice.png", invoice_png(), "image/png")},
            headers={"Idempotency-Key": f"smoke-{uuid4()}"},
        )
        queued = checked_json(submission, 202)
        location = submission.headers.get("Location")
        check(
            bool(location)
            and submission.url.join(location).path == f"/api/core/v1/pipelines/{queued['id']}",
            "integration receipt points to the Core pipeline",
        )
        run = wait_for_pipeline(web, queued["id"], timeout=RUN_TIMEOUT_SECONDS)
        [stage] = run["stage_results"]
        check(stage["stage_kind"] == "published_idp_workflow", "Core ran the published version")
        [document] = stage["output"]["documents"]
        check(document["pages_processed"] == 1, "IDP metered one page")
        case_id = run["case_id"]
        report_id = document["report"]["artifact_id"]
        report = checked_json(web.get(f"/cases/{case_id}/artifacts/{report_id}"), 200)
        check(isinstance(report["fields"].get("total_amount"), int | float), "IDP read the total")
        after = account_usage(web)
        check(after["pages_charged"] > before["pages_charged"], "Core recorded extraction credits")

        scan = checked_json(
            core.post(f"/cases/{case_id}/pipelines", json={"stages": [{"kind": "fraud_scan"}]}), 202
        )
        fraud = wait_for_pipeline(web, scan["id"], timeout=120, allow_review=True)
        [result] = fraud["stage_results"]
        check(
            result["stage_kind"] == "fraud_scan" and bool(result["analysis_id"]),
            "Fraud result is recorded on the same case",
        )
        analysis = checked_json(core.get(f"/fraud/analyses/{result['analysis_id']}"), 200)
        check(
            analysis["case_id"] == case_id
            and analysis["pipeline_id"] == scan["id"]
            and analysis["account_id"] == ACCOUNT
            and analysis["mode"] == "standalone",
            "Fraud report is readable",
        )
        wrong_tenant = web.get("/credits/usage", params={"account_id": "client-smoke-outside"})
        check(wrong_tenant.status_code == 403, "credits for another tenant are refused")
        check(core.get("/admin/tenants").status_code == 403, "the admin API is refused")
    print(f"Core smoke test passed in {round(time.monotonic() - started)} s", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core", action="store_true", help="Use the modular staging API.")
    if parser.parse_args().core:
        smoke_core()
    else:
        smoke_legacy()
