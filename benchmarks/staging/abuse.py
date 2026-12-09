# ruff: noqa: T201 - progress goes to stderr, the report to stdout
"""Cross-account, privilege and input abuse against staging (docs/testing/end-to-end.md, section 5).

    benchmarks/staging/second_tester.sh            # once: tester B in another client company
    benchmarks/staging/run.sh abuse benchmarks/corpus/.data/hostile > benchmark-reports/abuse.json

Tester A (client-repody-test) creates a case, a Fraud scan and a workflow. Tester B
(client-repody-test-b), an operator in another company, then tries to read, change and use them.
Every attempt must fail with 401, 403 or 404 (404 preferred: it does not confirm the ID exists),
and A's IDs must never appear in B's lists. Then forged tokens, operator calls to admin routes
and hostile inputs, where a sound API answers 4xx and never 5xx.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import sys
import time
from typing import Any

import httpx

DENIED = {401, 403, 404}


def token(client_id: str, secret: str) -> str:
    response = httpx.post(
        os.environ["REPODY_OIDC_TOKEN_URL"],
        data={"grant_type": "client_credentials", "client_id": client_id, "client_secret": secret},
        timeout=30,
    )
    response.raise_for_status()
    return response.json()["access_token"]


class Refreshing(httpx.Auth):
    """A tester's token, fetched again on 401: the scan-limit waits outlive a token."""

    def __init__(self, client_id: str, secret: str) -> None:
        self._args = (client_id, secret)
        self.token = token(*self._args)

    def auth_flow(self, request: httpx.Request):
        request.headers["Authorization"] = f"Bearer {self.token}"
        response = yield request
        if response.status_code == 401:
            self.token = token(*self._args)
            request.headers["Authorization"] = f"Bearer {self.token}"
            yield request


def _b64(data: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def forged_tokens(real: str) -> dict[str, str]:
    header, payload, signature = real.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    escalated = dict(claims, groups=["client-repody-test-b", "platform-admin"])
    expired = dict(claims, exp=int(time.time()) - 3600)
    return {
        "none-alg": f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64(escalated)}.",
        "payload-swapped": f"{header}.{_b64(escalated)}.{signature}",
        "expired-resigned-as-is": f"{header}.{_b64(expired)}.{signature}",
        "garbage": "not-a-token",
        "hs256-with-empty-key": f"{_b64({'alg': 'HS256', 'typ': 'JWT'})}.{_b64(escalated)}.",
    }


class Report:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []

    def expect(
        self, name: str, response: httpx.Response, allowed: set[int], note: str = ""
    ) -> None:
        ok = response.status_code in allowed
        self.checks.append(
            {
                "check": name,
                "status": response.status_code,
                "ok": ok,
                "allowed": sorted(allowed),
                "note": note,
                "body": None if ok else response.text[:240],
            }
        )
        print(f"{'ok  ' if ok else 'FAIL'} {response.status_code} {name}", file=sys.stderr)

    def fact(self, name: str, ok: bool, detail: Any) -> None:
        self.checks.append({"check": name, "ok": ok, "detail": detail})
        print(f"{'ok  ' if ok else 'FAIL'} {name}: {detail}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", help="unused; run.sh passes a corpus")
    parser.add_argument("--api-base", required=True)
    parser.add_argument("--build", required=True)
    args = parser.parse_args()
    base = args.api_base.rstrip("/")
    a_auth = Refreshing("repody-tester", os.environ["REPODY_OIDC_CLIENT_SECRET"])
    b_auth = Refreshing("repody-tester-b", os.environ["REPODY_TESTER_B_SECRET"])
    a = httpx.Client(base_url=base, auth=a_auth, timeout=60)
    b = httpx.Client(base_url=base, auth=b_auth, timeout=60)
    anon = httpx.Client(base_url=base, timeout=60)
    r = Report()
    pdf = b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj 2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"

    # --- A's resources ------------------------------------------------------------------
    case = a.post(
        "/cases/with-files",
        data={"case": json.dumps({"external_ref": f"abuse-{int(time.time())}"})},
        files={"files": ("a.pdf", pdf, "application/pdf")},
    ).json()
    artifact = case["artifacts"][0]["id"]
    workflow = next(
        w for w in a.get("/workflows", params={"limit": 100}).json() if w.get("published_version")
    )

    def start_scan() -> httpx.Response:
        return a.post(
            "/fraud/scans",
            headers={"Idempotency-Key": f"abuse-{case['id']}"},
            data={"document_type": "invoice", "locale": "fr", "case_id": case["id"]},
            files={"files": ("a.pdf", pdf, "application/pdf")},
        )

    response = start_scan()
    for _ in range(30):  # the account's hourly scan limit may be in use by another run
        if response.status_code != 429:
            break
        print("scan limit reached; waiting a minute", file=sys.stderr)
        time.sleep(60)
        response = start_scan()
    if response.status_code != 202:
        raise SystemExit(
            f"tester A could not start a scan: {response.status_code} {response.text[:200]}"
        )
    scan = response.json()
    state: dict[str, Any] = {}
    for _ in range(60):
        state = a.get(f"/fraud/scans/{scan['id']}").json()
        if state.get("status") not in ("queued", "running"):
            break
        time.sleep(2)
    analysis = state.get("analysis_id")
    me_b = b.get("/platform/me").json()
    r.fact(  # /platform/me has no account; the 404s below show the accounts are apart
        "tester B is another user",
        me_b.get("subject") != a.get("/platform/me").json().get("subject"),
        {"b": me_b.get("subject")},
    )

    # --- B against A's resources -----------------------------------------------------------
    r.expect("B reads A's case", b.get(f"/cases/{case['id']}"), DENIED)
    r.expect("B downloads A's file", b.get(f"/cases/{case['id']}/artifacts/{artifact}"), DENIED)
    r.expect("B lists A's case pipelines", b.get(f"/cases/{case['id']}/pipelines"), DENIED)
    r.expect("B reads A's scan", b.get(f"/fraud/scans/{scan['id']}"), DENIED)
    r.expect("B reads A's pipeline", b.get(f"/pipelines/{scan['id']}"), DENIED)
    r.expect("B cancels A's pipeline", b.post(f"/pipelines/{scan['id']}/cancel"), DENIED)
    if analysis:
        r.expect("B reads A's analysis", b.get(f"/fraud/analyses/{analysis}"), DENIED)
    r.expect("B reads A's workflow", b.get(f"/workflows/{workflow['id']}"), DENIED)
    r.expect(
        "B reads A's workflow version",
        b.get(f"/workflows/{workflow['id']}/versions/{workflow['published_version']}"),
        DENIED,
    )
    r.expect(
        "B duplicates A's workflow",
        b.post(f"/workflows/{workflow['id']}/duplicate", json={"name": "abuse copy"}),
        DENIED,
    )
    r.expect("B deletes A's workflow", b.delete(f"/workflows/{workflow['id']}"), DENIED)
    r.expect(
        "B starts a run on A's case",
        b.post(
            f"/cases/{case['id']}/pipelines",
            json={
                "stages": [
                    {
                        "kind": "idp_workflow",
                        "workflow_id": workflow["id"],
                        "workflow_version": workflow["published_version"],
                        "documents": [{"artifact_id": artifact, "template_id": "doc-invoice"}],
                    }
                ]
            },
        ),
        DENIED | {422},
    )
    r.expect(
        "B runs A's workflow", b.post(f"/workflows/{workflow['id']}/runs", json={}), DENIED | {422}
    )
    lists = {
        "cases": json.dumps(b.get("/cases", params={"limit": 100}).json()),
        "analyses": json.dumps(b.get("/fraud/analyses").json()),
        "workflows": json.dumps(b.get("/workflows", params={"limit": 100}).json()),
        "approvals": json.dumps(b.get("/approvals").json()),
        "audit": json.dumps(b.get("/audit-events").json()),
    }
    leaked = [
        k
        for k, v in lists.items()
        if case["id"] in str(v) or workflow["id"] in str(v) or scan["id"] in str(v)
    ]
    r.fact("A's IDs absent from every list B can read", not leaked, leaked)

    # With files, case_id names a new case's external_ref; it must never attach to A's case.
    # Runs after the list check, since B's own case then carries A's ID as its reference.
    response = b.post(
        "/fraud/scans",
        data={"document_type": "invoice", "locale": "fr", "case_id": case["id"]},
        files={"files": ("b.pdf", pdf, "application/pdf")},
    )
    body = response.json() if response.status_code == 202 else {}
    r.fact(
        "B scans into A's case",
        response.status_code in DENIED | {422} or body.get("case_id") not in (None, case["id"]),
        {"status": response.status_code, "case_id": body.get("case_id")},
    )
    if body.get("pipeline_id"):
        with contextlib.suppress(httpx.HTTPError):
            b.post(f"/pipelines/{body['pipeline_id']}/cancel")

    # --- a client admin on platform admin routes ------------------------------------------
    for method, path, body in (
        ("GET", "/admin/tenants", None),
        ("GET", "/admin/events", None),
        ("GET", "/admin/requests", None),
        ("POST", "/credits/grants", {"account_id": me_b.get("account"), "credits": 1_000_000}),
        ("PUT", "/admin/tenants/client-repody-test-b", {"name": "x"}),
    ):
        r.expect(
            f"client admin calls {method} {path}",
            b.request(method, path, json=body),
            {401, 403, 404, 422},
        )

    # --- forged and missing tokens ------------------------------------------------------------
    r.expect("no token", anon.get("/cases"), {401})
    for name, forged in forged_tokens(b_auth.token).items():
        r.expect(
            f"forged token: {name}",
            anon.get("/cases", headers={"Authorization": f"Bearer {forged}"}),
            {401},
        )

    four_eyes_and_idempotency(r, a, b, pdf)

    # --- hostile inputs, 4xx not 5xx ----------------------------------------------------------
    nested: Any = "x"
    for _ in range(5000):
        nested = {"a": nested}
    hostile_inputs = {
        "deeply nested case body": lambda: a.post(
            "/cases",
            content=json.dumps({"external_ref": "n", "metadata": nested}),
            headers={"Content-Type": "application/json"},
        ),
        "10 MB case body": lambda: a.post("/cases", json={"external_ref": "x" * 10_000_000}),
        "SQL in a filter": lambda: a.get("/cases", params={"status": "' OR 1=1 --"}),
        "huge limit": lambda: a.get("/cases", params={"limit": 10**9}),
        "negative limit": lambda: a.get("/cases", params={"limit": -1}),
        "path traversal ID": lambda: a.get("/cases/..%2F..%2Fadmin"),
        "NUL in ID": lambda: a.get("/cases/abc%00def"),
        "formula external_ref": lambda: a.post(
            "/cases", json={"external_ref": "=cmd|' /C calc'!A0"}
        ),
        "nested extracted_data": lambda: b.post(  # B: A's hourly scan limit is in use
            "/fraud/scans",
            headers={"Idempotency-Key": f"n-{time.time()}"},
            data={"document_type": "invoice", "locale": "fr", "extracted_data": json.dumps(nested)},
            files={"files": ("n.pdf", pdf, "application/pdf")},
        ),
        "unknown document_type": lambda: b.post(  # B: A's hourly scan limit is in use
            "/fraud/scans",
            data={"document_type": "../../etc", "locale": "fr"},
            files={"files": ("n.pdf", pdf, "application/pdf")},
        ),
        "workflow with 2000 rules": lambda: a.post(
            "/workflows/check-rules",
            json={
                "definition": {
                    "documents": [
                        {
                            "id": "d",
                            "documentType": "x",
                            "schema": [
                                {
                                    "id": "f",
                                    "name": "total",
                                    "templateType": "number",
                                    "description": "t",
                                }
                            ],
                        }
                    ],
                    "rules": [
                        {
                            "id": f"r{i}",
                            "name": "r",
                            "severity": "flag",
                            "conditions": [
                                {
                                    "left": {"kind": "field", "field": "total"},
                                    "operator": ">",
                                    "right": {"kind": "value", "value": i},
                                }
                            ],
                        }
                        for i in range(2000)
                    ],
                }
            },
        ),
        "rule with a 500-deep calc": lambda: a.post(
            "/workflows/check-rules",
            json={
                "definition": {
                    "documents": [
                        {
                            "id": "d",
                            "documentType": "x",
                            "schema": [
                                {
                                    "id": "f",
                                    "name": "total",
                                    "templateType": "number",
                                    "description": "t",
                                }
                            ],
                        }
                    ],
                    "rules": [
                        {
                            "id": "r",
                            "name": "r",
                            "severity": "flag",
                            "conditions": [
                                {
                                    "left": {"kind": "field", "field": "total"},
                                    "operator": "==",
                                    "right": deep_calc(500),
                                }
                            ],
                        }
                    ],
                }
            },
        ),
    }
    for name, call in hostile_inputs.items():
        try:
            try:
                response = call()
            except httpx.TransportError as exc:  # the server may drop a kept-alive connection
                print(f"{name}: {exc!r}; retrying once", file=sys.stderr)
                response = call()
            r.expect(
                f"input: {name}",
                response,
                set(range(200, 300)) | set(range(400, 500)),
                "any 2xx or 4xx is fine; a 5xx is not",
            )
        except httpx.HTTPError as exc:
            r.fact(f"input: {name}", False, f"connection error: {exc!r}"[:200])
    print(
        json.dumps(
            {"build": args.build, "failed": sum(not c["ok"] for c in r.checks), "checks": r.checks},
            ensure_ascii=False,
            indent=1,
        )
    )
    return 0


def four_eyes_and_idempotency(r: Report, a: httpx.Client, b: httpx.Client, pdf: bytes) -> None:
    """Maker and Checker rules, account_id in a body, and a reused Idempotency-Key."""
    other = a.post("/cases", json={"account_id": "client-repody-test-b", "external_ref": "x"})
    r.fact(
        "A names B's account in a new case body",
        other.status_code in {403, 422}
        or (other.status_code == 201 and other.json().get("account_id") != "client-repody-test-b"),
        {"status": other.status_code, "account_id": other.json().get("account_id")},
    )

    def approval(client: httpx.Client) -> str | None:
        case = client.post("/cases", json={"external_ref": f"four-eyes-{time.time()}"}).json()
        task = client.post(
            "/approvals",
            json={"case_id": case["id"], "stage_name": "abuse", "payload_snapshot": {"total": "1"}},
        )
        return task.json()["id"] if task.status_code == 201 else None

    def make(client: httpx.Client, tid: str, path: str, value: Any) -> httpx.Response:
        body = {"overrides": [{"field_path": path, "after_value": value, "reason": "abuse"}]}
        return client.post(f"/approvals/{tid}/make", json=body)

    tid = approval(a)
    r.fact("A opens an approval on its own case", tid is not None, tid)
    if tid is None:
        return
    r.expect("B reads A's approval", b.get(f"/approvals/{tid}"), DENIED)
    r.expect("B makes A's approval", b.post(f"/approvals/{tid}/make", json={}), DENIED)
    r.expect(
        "B checks A's approval",
        b.post(f"/approvals/{tid}/check", json={"decision": "approved"}),
        DENIED,
    )
    r.expect(
        "operator A has no checker permission",
        a.post(f"/approvals/{tid}/check", json={}),
        {403, 422},
    )

    # B is operator and admin in its own account: it holds approval:make and approval:check.
    btid = approval(b)
    r.fact("B (admin) opens an approval", btid is not None, btid)
    if btid is not None:
        r.expect(
            "checker before any maker",
            b.post(f"/approvals/{btid}/check", json={"decision": "approved"}),
            {409},
        )
        r.expect("maker review", make(b, btid, "total", "2"), {200})
        own = b.post(f"/approvals/{btid}/check", json={"decision": "approved"})
        r.fact(
            "the maker approves their own review (four eyes)",
            own.status_code == 403 and "four-eyes" in own.text.lower(),
            {"status": own.status_code, "body": own.text[:160]},
        )
        after = b.get(f"/approvals/{btid}").json()
        r.fact(
            "the approval still waits for another person",
            after.get("status") == "waiting_checker" and after.get("checker_sub") is None,
            {"status": after.get("status"), "checker": after.get("checker_sub")},
        )
    deep: Any = 1
    for _ in range(3000):
        deep = [deep]
    for name, path, value in (
        ("a dunder key", "__class__", 1),
        ("a list index on a text value", "total.0", 1),
        ("a path below a missing parent", "missing.total", 1),
        ("a 3000-deep value", "total", deep),
    ):
        one = approval(a)
        if one is not None:
            r.expect(f"maker override with {name}", make(a, one, path, value), {200, 422})

    # The same Idempotency-Key with a different request must not silently return the first job.
    key = f"idem-{int(time.time())}"
    first = b.post(
        "/fraud/scans",
        headers={"Idempotency-Key": key},
        data={"document_type": "invoice", "locale": "fr"},
        files={"files": ("one.pdf", pdf, "application/pdf")},
    )
    second = b.post(
        "/fraud/scans",
        headers={"Idempotency-Key": key},
        data={"document_type": "payslip", "locale": "ar"},
        files={"files": ("two.pdf", pdf + b"%changed", "application/pdf")},
    )
    same = first.status_code == 202 and second.status_code == 202
    same = same and first.json().get("id") == second.json().get("id")
    r.fact(
        "a reused Idempotency-Key with another body is refused",
        second.status_code in {409, 422},
        {"first": first.status_code, "second": second.status_code, "same_job": same},
    )
    for job in (first, second):
        if job.status_code == 202 and job.json().get("pipeline_id"):
            with contextlib.suppress(httpx.HTTPError):
                b.post(f"/pipelines/{job.json()['pipeline_id']}/cancel")


def deep_calc(depth: int) -> dict[str, Any]:
    node: dict[str, Any] = {"kind": "field", "field": "total"}
    for _ in range(depth):
        node = {"kind": "calc", "op": "+", "args": [node, {"kind": "value", "value": 1}]}
    return node


if __name__ == "__main__":
    raise SystemExit(main())
