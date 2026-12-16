# ruff: noqa: T201 - progress goes to stderr, the report to stdout
"""Send the hostile uploads (benchmarks/corpus/hostile.py) to staging and record what happens.

    benchmarks/staging/run.sh hostile benchmarks/corpus/.data/hostile > benchmark-reports/hostile.json

For each file: upload it as a case, run the invoice IDP workflow on it, and scan it with Fraud.
A sound platform answers a bad upload with a 4xx, never a 5xx, and ends a run on a bad file
as failed with a reason, within its timeout, without taking a worker down.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

TERMINAL = {"done", "rejected", "failed", "cancelled", "waiting_approval"}


class TesterAuth(httpx.Auth):
    def __init__(self) -> None:
        self.token = ""

    def _fetch(self) -> str:
        response = httpx.post(
            os.environ["REPODY_OIDC_TOKEN_URL"],
            data={
                "grant_type": "client_credentials",
                "client_id": os.environ.get("REPODY_OIDC_CLIENT_ID", "repody-tester"),
                "client_secret": os.environ["REPODY_OIDC_CLIENT_SECRET"],
            },
            timeout=30,
        )
        response.raise_for_status()
        return response.json()["access_token"]

    def auth_flow(self, request: httpx.Request):
        self.token = self.token or self._fetch()
        request.headers["Authorization"] = f"Bearer {self.token}"
        response = yield request
        if response.status_code == 401:
            self.token = self._fetch()
            request.headers["Authorization"] = f"Bearer {self.token}"
            yield request


def _wait(api: httpx.Client, url: str, timeout: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        state = api.get(url).json()
        if state.get("status") in TERMINAL or time.monotonic() > deadline:
            return state
        time.sleep(3)


def _workflow(api: httpx.Client) -> tuple[str, int, str]:
    for wf in api.get("/workflows", params={"limit": 100}).json():
        if wf.get("name") == "Test plan: invoice 3" and wf.get("published_version"):
            return wf["id"], int(wf["published_version"]), "doc-invoice"
    raise SystemExit("run the IDP harness once first: it publishes 'Test plan: invoice 3'")


def one(
    api: httpx.Client, root: Path, sample: dict[str, Any], workflow: tuple[str, int, str], run: str
) -> dict[str, Any]:
    data = (root / sample["path"]).read_bytes()
    out: dict[str, Any] = {k: sample[k] for k in ("id", "name", "expect")} | {"bytes": len(data)}
    started = time.monotonic()
    upload = api.post(
        "/cases/with-files",
        data={"case": json.dumps({"external_ref": f"hostile-{run}-{sample['id']}"})},
        files={"files": (sample["name"], data, "application/octet-stream")},
    )
    out["upload"] = upload.status_code
    out["upload_detail"] = upload.text[:200] if upload.status_code >= 400 else None
    if upload.status_code == 201:
        case = upload.json()
        artifact = case["artifacts"][0]
        out["stored_name"] = artifact.get("filename") or artifact.get("name")
        workflow_id, version, doc = workflow
        stage = {"kind": "idp_workflow", "workflow_id": workflow_id, "workflow_version": version,
                 "documents": [{"artifact_id": artifact["id"], "template_id": doc}]}  # fmt: skip
        started_run = api.post(f"/cases/{case['id']}/pipelines", json={"stages": [stage]})
        out["idp_start"] = started_run.status_code
        if started_run.status_code == 202:
            pipeline = started_run.json()["id"]
            state = _wait(api, f"/pipelines/{pipeline}", 600)
            out["idp"] = state.get("status")
            out["idp_error"] = (state.get("error") or "")[:200] or None
            results = state.get("stage_results") or []
            out["idp_stage"] = [(r.get("status"), (r.get("error") or "")[:160]) for r in results]
            if state.get("status") not in TERMINAL - {"waiting_approval"}:
                api.post(f"/pipelines/{pipeline}/cancel")
    scan = api.post(
        "/fraud/scans",
        headers={"Idempotency-Key": f"hostile-{run}-{sample['id']}"},
        data={"document_type": "invoice", "locale": "fr", "extracted_data": "{}"},
        files={"files": (sample["name"], data, "application/octet-stream")},
    )
    out["fraud_start"] = scan.status_code
    out["fraud_detail"] = scan.text[:200] if scan.status_code >= 400 else None
    if scan.status_code == 202:
        job = scan.json()["id"]
        state = _wait(api, f"/fraud/scans/{job}", 300)
        out["fraud"] = state.get("status")
        out["fraud_error"] = (state.get("error") or "")[:200] or None
        if state.get("analysis_id"):
            report = api.get(f"/fraud/analyses/{state['analysis_id']}").json()
            out["fraud_band"] = report.get("decision_band")
            out["fraud_codes"] = sorted({f["code"] for f in report.get("findings", [])})
        if state.get("status") not in TERMINAL - {"waiting_approval"}:
            api.post(f"/pipelines/{job}/cancel")
    out["seconds"] = round(time.monotonic() - started, 1)
    server_errors = [k for k in ("upload", "idp_start", "fraud_start") if out.get(k, 0) >= 500]
    out["verdict"] = "server_error" if server_errors else "ok"
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--api-base", required=True)
    parser.add_argument("--build", required=True)
    args = parser.parse_args()
    samples = json.loads(args.manifest.read_text("utf-8"))["samples"]
    run = str(int(time.time()))
    rows = []
    with httpx.Client(
        base_url=args.api_base.rstrip("/"), auth=TesterAuth(), timeout=180, trust_env=False
    ) as api:
        workflow = _workflow(api)
        for sample in samples:
            try:
                row = one(api, args.manifest.parent, sample, workflow, run)
            except Exception as exc:  # noqa: BLE001 - recorded per file
                row = {
                    "id": sample["id"],
                    "name": sample["name"],
                    "verdict": "harness_error",
                    "error": repr(exc)[:300],
                }
            print(
                f"{row['id']} {row['name'][:40]!r}: {row.get('upload')} idp={row.get('idp')} fraud={row.get('fraud')}",
                file=sys.stderr,
            )
            rows.append(row)
    print(json.dumps({"build": args.build, "files": rows}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
