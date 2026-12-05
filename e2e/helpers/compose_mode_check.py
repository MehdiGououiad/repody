# ruff: noqa: S101, S603, T201 - assertions and fixed Docker commands in a smoke test
"""Verify independently deployed Repody modules against real Compose services.

Build the platform images before running this script. IDP modes use a deterministic
inference fixture by default. Supply --model-url to use a different inference endpoint.
"""

import argparse
import io
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pikepdf
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from PIL import Image

from repody_common.entitlements import LicenseClaims, sign_license_token

ROOT = Path(__file__).resolve().parents[2]
PROFILES = ("idp", "fraud")
INVOICE_NAME = "invoice.pdf"
PDF_MIME_TYPE = "application/pdf"
CORE = "/api/core/v1"
IDP = "/api/v1"
FRAUD = "/api/core/v1/fraud"
FIXTURE_MODEL_URL = "http://model-fixture:8081/v1"


def eventually[T](check: Callable[[], T | None], timeframe: int, label: str) -> T:
    deadline = time.monotonic() + timeframe
    while time.monotonic() < deadline:
        result = check()
        if result is not None:
            return result
        time.sleep(1)
    raise AssertionError(f"Timed out waiting for {label}")


def data(response: httpx.Response, expected: int) -> Any:
    if response.status_code != expected:
        raise AssertionError(
            f"{response.request.method} {response.request.url.path}: "
            f"expected {expected}, got {response.status_code}"
        )
    return response.json()


def invoice() -> bytes:
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page()
        font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica
            )
        )
        page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
        page.Contents = pdf.make_stream(
            b"BT /F1 22 Tf 64 720 Td (INVOICE) Tj 0 -42 Td (Total amount: 123.45 EUR) Tj ET"
        )
        file = io.BytesIO()
        pdf.save(file)
        return file.getvalue()


def setup_workflow(client: httpx.Client) -> str:
    workflow = data(client.post(f"{IDP}/workflows", json={"name": "Compose test invoice"}), 201)
    workflow_id = workflow["id"]
    data(
        client.put(
            f"{IDP}/workflows/{workflow_id}",
            json={
                "name": "Compose test invoice",
                "documents": [
                    {
                        "id": "invoice",
                        "documentType": "Invoice",
                        "schema": [
                            {
                                "id": "total",
                                "name": "Total Amount",
                                "templateType": "number",
                                "description": "The total amount in EUR printed after Total amount",
                            },
                        ],
                    }
                ],
                "rules": [],
            },
        ),
        200,
    )
    data(client.post(f"{IDP}/workflows/{workflow_id}/deploy"), 200)
    return workflow_id


def check_entitlements(client: httpx.Client, active: tuple[str, ...]) -> None:
    assert data(client.get(f"{CORE}/platform/modules"), 200)["modules"] == list(active)
    expected_home = (
        "/hub" if len(active) > 1 else {"idp": "/dashboard", "fraud": "/fraud"}[active[0]]
    )
    res = client.get("/")
    assert res.is_redirect
    assert res.headers["location"].endswith(expected_home)
    for module, probe, page in (
        ("idp", f"{IDP}/healthz", "/dashboard"),
        ("fraud", f"{FRAUD}/analyses?limit=1", "/fraud"),
    ):
        expected = 200 if module in active else 404
        assert client.get(probe).status_code == expected
        assert client.get(page).status_code == expected


def check_disabled_stage(client: httpx.Client, stage: dict[str, str]) -> None:
    case = data(client.post(f"{CORE}/cases", json={}), 201)
    denied = client.post(f"{CORE}/cases/{case['id']}/pipelines", json={"stages": [stage]})
    assert denied.status_code == 403


def check_idp(client: httpx.Client, pdf: bytes) -> None:
    workflow_id = setup_workflow(client)
    started = data(
        client.post(
            f"{IDP}/workflows/{workflow_id}/runs",
            files={"files": (INVOICE_NAME, pdf, PDF_MIME_TYPE)},
            data={"documents": "Invoice"},
        ),
        202,
    )

    def result() -> dict[str, Any] | None:
        run = data(client.get(f"{IDP}/runs/{started['runId']}"), 200)
        assert run["status"] != "failed"
        return run if run["status"] == "done" else None

    final = eventually(result, 360, "standalone IDP extraction")
    assert "123.45" in json.dumps(final["result"])


def check_idp_documents(client: httpx.Client, pdf: bytes, *, with_fraud: bool = False) -> None:
    case = data(
        client.post(
            f"{CORE}/cases/with-files",
            data={"case": "{}"},
            files=[
                ("files", (name, pdf, PDF_MIME_TYPE)) for name in ("invoice.pdf", "receipt.pdf")
            ],
        ),
        201,
    )
    sources = case["artifacts"]
    entries = [
        {
            "artifact_id": artifact["id"],
            "template": {
                "id": name,
                "documentType": name.title(),
                "schema": [{"id": "total", "name": field, "templateType": "number"}],
            },
        }
        for artifact, name, field in zip(
            reversed(sources),
            ("receipt", "invoice"),
            ("Receipt Total", "Invoice Total"),
            strict=True,
        )
    ]
    url = f"{CORE}/cases/{case['id']}/pipelines"
    rejected = client.post(
        url,
        json={
            "stages": [
                {"kind": "idp_documents", "documents": [entries[0] | {"artifact_id": "missing"}]}
            ]
        },
    )
    assert rejected.status_code == 422
    rules = [
        {
            "id": "invoice-total",
            "name": "Invoice total meets minimum",
            "appliesTo": ["invoice"],
            "severity": "reject",
            "conditions": [
                {
                    "left": {"kind": "field", "field": "Invoice Total"},
                    "operator": ">=",
                    "right": {"kind": "literal", "value": "100"},
                }
            ],
        }
    ]
    definition = {"documents": [entry["template"] for entry in entries], "rules": rules}
    draft = data(
        client.post(
            f"{CORE}/workflows", json={"name": "Published invoice check", "definition": definition}
        ),
        201,
    )
    workflow = f"{CORE}/workflows/{draft['id']}"
    published = data(client.post(workflow + "/publish", json={"expected_revision": 1}), 200)
    assert published["version"] == 1
    data(
        client.put(
            workflow + "/draft",
            json={"name": "Next draft", "expected_revision": 1, "definition": {}},
        ),
        200,
    )
    assert data(client.get(workflow + "/versions/1"), 200)["name"] == draft["name"]
    copied = data(client.post(workflow + "/duplicate", json={"name": "Copy of Next draft"}), 201)
    assert copied["published_version"] is None
    assert copied["definition"]["documents"] == []
    prepared = data(client.get(f"{CORE}/workflows", params={"published_only": "true"}), 200)
    assert [candidate["id"] for candidate in prepared] == [draft["id"]]
    stages: list[dict[str, Any]] = [
        {
            "kind": "idp_workflow",
            "workflow_id": draft["id"],
            "documents": [
                {"artifact_id": entry["artifact_id"], "template_id": entry["template"]["id"]}
                for entry in entries
            ],
        }
    ]
    if with_fraud:
        stages.append({"kind": "fraud_post_verify"})
        started = data(client.post(url, json={"stages": stages}), 202)
    else:
        run_request = {
            "files": [
                ("files", (f"{name}.pdf", pdf, PDF_MIME_TYPE)) for name in ("receipt", "invoice")
            ],
            "data": {"documents": ["receipt", "invoice"], "workflow_version": "1"},
            "headers": {"Idempotency-Key": "published-invoice-direct-run"},
        }
        accepted = client.post(workflow + "/runs", **run_request)
        started = data(accepted, 202)
        assert (
            accepted.url.join(accepted.headers["Location"]).path
            == f"{CORE}/pipelines/{started['id']}"
        )
        retried = data(client.post(workflow + "/runs", **run_request), 202)
        assert (retried["id"], retried["case_id"]) == (started["id"], started["case_id"])
        case = data(client.get(f"{CORE}/cases/{started['case_id']}"), 200)
        source_ids = [
            artifact["id"]
            for artifact in sorted(case["artifacts"], key=lambda item: item["position"])
        ]
        for entry, artifact_id in zip(entries, source_ids, strict=True):
            entry["artifact_id"] = artifact_id
        url = f"{CORE}/cases/{case['id']}/pipelines"
        stages[0]["documents"] = [
            {"artifact_id": entry["artifact_id"], "template_id": entry["template"]["id"]}
            for entry in entries
        ]
    assert started["stages"][0]["workflow_version"] == 1

    def finished() -> dict[str, Any] | None:
        run = data(client.get(f"{CORE}/pipelines/{started['id']}"), 200)
        assert run["status"] not in {"failed", "rejected", "waiting_approval"}, run.get("error")
        return run if run["status"] == "done" else None

    run = eventually(finished, 180, "per-document IDP extraction through Core")
    [stage, *remaining] = run["stage_results"]
    assert stage["stage_kind"] == "published_idp_workflow"
    assert [row["stage_kind"] for row in remaining] == (["fraud_post_verify"] if with_fraud else [])
    documents = stage["output"]["documents"]
    assert stage["output"]["pages_processed"] == 2
    assert stage["output"]["rule_counts"] == {"passed": 1}
    assert [document["template_id"] for document in documents] == ["receipt", "invoice"]
    for entry, document in zip(entries, documents, strict=True):
        report = document["report"]
        assert report["source_artifact_id"] == entry["artifact_id"]
        contents = data(
            client.get(f"{CORE}/cases/{case['id']}/artifacts/{report['artifact_id']}"), 200
        )
        field_name = entry["template"]["schema"][0]["name"]
        assert contents["fields"] == {field_name: 123.45}
    rules_id = stage["output"]["rule_report"]["artifact_id"]
    rule_report = data(client.get(f"{CORE}/cases/{case['id']}/artifacts/{rules_id}"), 200)
    assert rule_report["engine_version"]
    assert [(r["ruleId"], r["status"]) for r in rule_report["results"]] == [
        ("invoice-total", "passed")
    ]
    assert client.delete(workflow).status_code == 204
    assert client.post(url, json={"stages": stages}).status_code == 404
    assert data(client.get(workflow + "/versions/1"), 200) == published
    assert data(client.get(f"{CORE}/pipelines/{started['id']}"), 200)["status"] == "done"
    print("PASS Core workflow lifecycle, IDP extraction, and rule artifacts", flush=True)


def check_fraud(
    client: httpx.Client,
    pdf: bytes,
    compose: Callable[..., None],
) -> None:
    image = io.BytesIO()
    Image.new("RGB", (128, 128), "white").save(image, format="PNG")

    def submit(*, key: str, review: bool = False) -> httpx.Response:
        files = [("files", (INVOICE_NAME, pdf, PDF_MIME_TYPE))]
        if review:
            files.append(("files", ("scan.png", image.getvalue(), "image/png")))
        return client.post(
            f"{FRAUD}/scans",
            headers={"Idempotency-Key": key},
            files=files,
            data={"document_type": "invoice"},
        )

    def wait_for_report(job: dict[str, Any], expected: str) -> dict[str, Any]:
        job_url = f"{FRAUD}/scans/{job['id']}"

        def result() -> str | None:
            status = data(client.get(job_url), 200)
            assert status["status"] not in {"failed", "cancelled"}, status.get("error")
            return status["analysis_id"] if status["status"] == expected else None

        analysis_id = eventually(result, 180, "Core-orchestrated Fraud scan")
        return data(client.get(f"{FRAUD}/analyses/{analysis_id}"), 200)

    assert (
        client.post(f"{FRAUD}/scans", data={"extracted_data": '{"total":100}'}).status_code == 422
    )
    accepted = submit(key="initial-invoice", review=True)
    initial = data(accepted, 202)
    assert accepted.headers["Location"] == f"/v1/fraud/scans/{initial['id']}"
    report = wait_for_report(initial, "waiting_approval")
    codes = {finding["code"] for finding in report["findings"]}
    assert "INCOMPLETE_PAGE_COVERAGE" in codes
    assert report["requires_four_eyes"]
    approval_path = f"{CORE}/approvals/{initial['id']}:review:0"
    approval = data(client.get(approval_path), 200)
    assert approval["payload_snapshot"]["fraud_analysis_id"] == report["id"]
    approve(client, approval_path)
    assert wait_for_report(initial, "done")["id"] == report["id"]

    compose("stop", "fraud-worker")
    cancelled = data(submit(key="cancel-invoice"), 202)
    cancelled_url = f"{FRAUD}/scans/{cancelled['id']}"
    assert data(client.get(cancelled_url), 200)["status"] in {"queued", "running"}
    assert (
        data(client.post(f"{CORE}/pipelines/{cancelled['id']}/cancel"), 200)["status"]
        == "cancelled"
    )

    case_count = data(client.get(f"{CORE}/cases"), 200)["total"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(submit, key="restart-invoice") for _ in range(2)]
        jobs = [data(request.result(), 202) for request in requests]
    assert jobs[0]["id"] == jobs[1]["id"]
    assert jobs[0]["case_id"] == jobs[1]["case_id"]
    assert data(client.get(f"{CORE}/cases"), 200)["total"] == case_count + 1

    compose("up", "-d", "--no-deps", "--no-recreate", "fraud-worker")

    recovered = wait_for_report(jobs[0], "done")
    assert recovered["findings"] == []
    assert not recovered["requires_four_eyes"]
    final = data(client.get(cancelled_url), 200)
    assert final["status"] == "cancelled"
    assert final["analysis_id"] is None
    assert data(client.get(f"{FRAUD}/analyses"), 200)["total"] == 2

    art_id = recovered["generated_artifacts"][0]["artifact_id"]
    evidence = client.get(f"{FRAUD}/analyses/{recovered['id']}/artifacts/{art_id}")
    assert evidence.status_code == 200
    assert evidence.content.startswith(b"\x89PNG")
    print("PASS Fraud scans, Four-Eyes, idempotency, cancellation, and evidence", flush=True)


def approve(client: httpx.Client, path: str) -> None:
    maker = data(client.post(path + "/make", json={}, headers={"X-Dev-User": "maker"}), 200)
    checker = {"decision": "approved", "expected_updated_at": maker["updated_at"]}
    assert (
        client.post(path + "/check", json=checker, headers={"X-Dev-User": "maker"}).status_code
        == 403
    )
    data(client.post(path + "/check", json=checker, headers={"X-Dev-User": "checker"}), 200)


def check_pipeline(client: httpx.Client, pdf: bytes) -> None:
    workflow_id = setup_workflow(client)
    case = data(
        client.post(
            f"{CORE}/cases/with-files",
            data={"case": "{}"},
            files={"files": (INVOICE_NAME, pdf, PDF_MIME_TYPE)},
        ),
        201,
    )
    run = data(
        client.post(
            f"{CORE}/cases/{case['id']}/pipelines",
            json={
                "stages": [
                    {"kind": "idp", "workflow_id": workflow_id},
                    {"kind": "fraud_post_verify", "document_type": "invoice"},
                    {"kind": "four_eyes_gate"},
                ]
            },
        ),
        202,
    )
    run_id = run["id"]
    seen: set[str] = set()

    def finished() -> dict[str, Any] | None:
        state = data(client.get(f"{CORE}/pipelines/{run_id}"), 200)
        assert state["status"] not in {"rejected", "failed"}
        # Fraud may insert a review at position 1 before the explicit gate at position 2.
        for position in (1, 2):
            approval = f"{run_id}:review:{position}"
            if approval in seen:
                continue
            path = f"{CORE}/approvals/{approval}"
            response = client.get(path)
            if response.status_code == 404:
                continue
            assert "123.45" in json.dumps(data(response, 200)["payload_snapshot"])
            approve(client, path)
            seen.add(approval)
        return state if state["status"] == "done" else None

    assert eventually(finished, 420, "IDP to Fraud pipeline")["finished_at"]
    assert f"{run_id}:review:2" in seen
    reports = data(client.get(f"{FRAUD}/analyses"), 200)["items"]
    matches = [report for report in reports if report["case_id"] == case["id"]]
    assert [report["mode"] for report in matches] == ["post_verify"]
    assert matches[0]["document_type"] == "invoice"
    assert matches[0]["findings_count"] == 0


def build_environment(image_tag: str, model_url: str | None) -> dict[str, str]:
    key = Ed25519PrivateKey.generate()
    private_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    public_pem = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    now = datetime.now(UTC)
    license_token = sign_license_token(
        LicenseClaims(
            customer_id="compose-fixture",
            modules=PROFILES,
            issued_at=now - timedelta(minutes=2),
            expires_at=now + timedelta(days=1),
        ),
        private_pem,
    )
    return {
        **{
            name: secrets.token_hex(24)
            for name in (
                "POSTGRES_PASSWORD",
                "REPODY_CORE_DB_PASSWORD",
                "REPODY_IDP_DB_PASSWORD",
                "HATCHET_DB_PASSWORD",
                "KEYCLOAK_DB_PASSWORD",
                "S3_SECRET_KEY",
                "AUTH_SECRET",
                "AUTH_KEYCLOAK_CLIENT_SECRET",
            )
        },
        "HATCHET_ADMIN_PASSWORD": "Aa!" + secrets.token_hex(24),
        "KEYCLOAK_BOOTSTRAP_PASSWORD": secrets.token_hex(24),
        "OIDC_ENABLED": "false",
        "DEPLOYMENT_ENVIRONMENT": "development",
        "REPODY_LICENSE_TOKEN": license_token,
        "REPODY_LICENSE_PUBLIC_KEY_PEM": public_pem,
        "AUDIT_INFERENCE_BASE_URL": model_url or FIXTURE_MODEL_URL,
        "AUDIT_INFERENCE_MODEL": "nuextract3-q8_0",
        **({"AUDIT_INFERENCE_API_KEY": "compose-fixture"} if model_url is None else {}),
        **{
            f"REPODY_{name.upper()}_IMAGE": f"repody-{name}:{image_tag}"
            for name in ("core", "backend", "fraud", "web")
        },
    }


def run_edition(
    active: tuple[str, ...], pdf: bytes, configuration: dict[str, str], *, browser: bool = False
) -> None:
    project = "repody-mode-test-" + uuid4().hex[:10]
    with tempfile.TemporaryDirectory(prefix=project) as temp:
        ports = Path(temp) / "ports.yaml"
        ports.write_text(
            'services:\n  web:\n    ports: !override ["127.0.0.1::3000"]\n'
            '  hatchet-lite:\n    ports: !override ["127.0.0.1::8888"]\n',
            encoding="utf-8",
        )
        base = [
            "docker",
            "compose",
            "-p",
            project,
            "-f",
            "deploy/compose.modules.yaml",
            "-f",
            str(ports),
        ]
        if "idp" in active and configuration["AUDIT_INFERENCE_BASE_URL"] == FIXTURE_MODEL_URL:
            base.extend(("-f", "e2e/helpers/compose-model-fixture.yaml"))
        # Exercise the single selector. Ignore local application configuration.
        env_file = Path(temp) / "empty.env"
        env_file.touch()
        base[2:2] = ["--env-file", str(env_file)]
        env = {**os.environ, **configuration, "COMPOSE_PROFILES": ",".join(active)}
        env.pop("REPODY_ENABLED_MODULES", None)
        try:
            startup = subprocess.run(
                [*base, "up", "-d", "--pull", "missing"], cwd=ROOT, env=env, check=False
            )
            if startup.returncode:
                migrations = ["core-migrate", *(f"{module}-migrate" for module in active)]
                result = subprocess.run(
                    [*base, "logs", "--no-color", "--tail", "12", *migrations],
                    cwd=ROOT,
                    env=env,
                    check=False,
                    capture_output=True,
                    text=True,
                )
                diagnostic = result.stdout
                for value in configuration.values():
                    diagnostic = diagnostic.replace(value, "<fixture-value>")
                print(diagnostic)
                startup.check_returncode()
            port = subprocess.check_output(
                [*base, "port", "web", "3000"], cwd=ROOT, env=env, text=True
            ).strip()
            services = set(
                subprocess.check_output(
                    [*base, "ps", "--status", "running", "--services"], cwd=ROOT, env=env, text=True
                ).split()
            )
            for module in PROFILES:
                assert (f"{module}-worker" in services) == (module in active)
            assert ("idp-api" in services) == ("idp" in active)
            assert "fraud-api" not in services
            host, _, mapped_port = port.rpartition(":")
            if host != "127.0.0.1" or not mapped_port.isdecimal():
                raise RuntimeError("Compose must publish the smoke test on IPv4 loopback.")
            # The disposable web container is accessible only on the host loopback.
            endpoint = httpx.URL(scheme="http", host=host, port=int(mapped_port))
            with httpx.Client(base_url=endpoint, timeout=35, trust_env=False) as client:

                def ready() -> bool | None:
                    try:
                        return True if client.get(f"{CORE}/healthz").status_code == 200 else None
                    except httpx.TransportError:
                        return None

                eventually(ready, 120, "Core through the web proxy")
                check_entitlements(client, active)

                def compose(*args: str) -> None:
                    subprocess.run([*base, *args], cwd=ROOT, env=env, check=True)

                if active == ("fraud",):
                    check_disabled_stage(client, {"kind": "idp", "workflow_id": "disabled"})
                    check_fraud(client, pdf, compose)
                else:
                    if active == ("idp",):
                        check_disabled_stage(client, {"kind": "fraud_post_verify"})
                        check_idp(client, pdf)
                    else:
                        check_pipeline(client, pdf)
                    compose("stop", "idp-api", "idp-worker")
                    base.extend(("-f", "e2e/helpers/compose-idp-extraction-worker.yaml"))
                    compose("up", "-d", "--no-deps", "--wait", "--wait-timeout", "90", "idp-worker")
                    check_idp_documents(client, pdf, with_fraud="fraud" in active)
                    if browser:
                        node = shutil.which("node")
                        playwright = ROOT / "node_modules" / "@playwright" / "test" / "cli.js"
                        if node is None or not playwright.is_file():
                            raise RuntimeError(
                                "Install Node.js and the workspace packages for the browser test."
                            )
                        subprocess.run(
                            [
                                node,
                                str(playwright),
                                "test",
                                "--config",
                                "e2e/helpers/modular.playwright.config.mjs",
                                "--reporter",
                                "list",
                                "--output",
                                str(Path(temp) / "browser"),
                                "e2e/tests/10-case-workflow.spec.ts",
                            ],
                            cwd=ROOT,
                            env={**os.environ, "E2E_CORE_WORKFLOW_WEB_URL": str(endpoint)},
                            check=True,
                        )
                print("PASS", "+".join(active), flush=True)
        finally:
            subprocess.run(
                [*base, "down", "--volumes", "--timeout", "15"], cwd=ROOT, env=env, check=True
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image-tag", default="dev")
    parser.add_argument("--browser", action="store_true", help="Check the case drawer in Chromium")
    parser.add_argument("--model-url", help="Inference endpoint reachable from Docker")
    parser.add_argument("--mode", choices=("idp", "fraud", "both"), action="append")
    args = parser.parse_args()
    configuration = build_environment(args.image_tag, args.model_url)
    pdf = invoice()
    for mode in args.mode or ("fraud", "idp", "both"):
        run_edition(
            PROFILES if mode == "both" else (mode,), pdf, configuration, browser=args.browser
        )


if __name__ == "__main__":
    main()
