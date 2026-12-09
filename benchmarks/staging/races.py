# ruff: noqa: T201 - a CLI (progress on stderr, record on stdout)
"""Concurrency races on staging (docs/testing/end-to-end.md, section 6).

1. Credits: a fresh account holds exactly 5 credits (CREDITS=5 tops it up to 5, never down). 20 pipelines on one-page images (1 credit hold each)
   start at the same instant. Expected: 5 accepted (202), 15 refused (402), never a negative balance.
   The accepted runs are cancelled at once; a run whose extraction had begun is charged its hold.
2. Four-Eyes: approval tasks in account B, decided at the same instant by
   - the same Checker twice (a double click), with and without expected_updated_at;
   - two Checkers, one approving and one rejecting;
   - two Makers signing at once.
   Expected: one 200, the other 409; one decision on the task.

Identities: --credit-client (an operator alone in its account), B repody-tester-b (Maker), repody-reviewer-b and
repody-reviewer-b2 (Checkers). Make them with replay_accounts.sh. Secrets come from the environment
(REPODY_SECRET_<CLIENT_ID>, REPODY_TESTER_B_SECRET), never printed.

    CREDITS=5 ACCOUNTS=client-repody-test-e benchmarks/staging/run.sh races benchmarks/corpus/.data/races       --credit-client repody-tester-e
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

FINAL = {"done", "rejected", "failed", "cancelled"}


def log(message: str) -> None:
    print(f"{datetime.now(UTC):%H:%M:%S} {message}", file=sys.stderr, flush=True)


def secret(client_id: str, env: str = "") -> str:
    for name in (env, "REPODY_SECRET_" + client_id.upper().replace("-", "_")):
        if name and os.environ.get(name):
            return os.environ[name].strip()
    raise SystemExit(f"no secret for {client_id}")


def client(base: str, client_id: str, secret_value: str) -> httpx.Client:
    token = httpx.post(
        os.environ["REPODY_OIDC_TOKEN_URL"],
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": secret_value,
        },
        timeout=30,
    )
    token.raise_for_status()
    return httpx.Client(
        base_url=base.rstrip("/"),
        headers={"Authorization": f"Bearer {token.json()['access_token']}"},
        timeout=60,
        trust_env=False,
        limits=httpx.Limits(max_connections=40),
    )


def at_once(calls: list[Any]) -> list[httpx.Response]:
    """Run the calls in threads released by one barrier, so they reach the API together."""
    barrier = threading.Barrier(len(calls))

    def run(fn: Any) -> httpx.Response:
        barrier.wait()
        return fn()

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(run, calls))


def available(api: httpx.Client) -> int:
    usage = api.get("/credits/usage")
    usage.raise_for_status()
    accounts = usage.json()["accounts"]
    return int(accounts[0]["available"]) if accounts else 0


def workflow(api: httpx.Client, spec_path: Path) -> tuple[str, int, str]:
    spec = json.loads(spec_path.read_text("utf-8"))
    listed = api.get("/workflows", params={"limit": 100})
    listed.raise_for_status()
    found = next(
        (w for w in listed.json() if w.get("name") == spec["name"] and w.get("published_version")),
        None,
    )
    if found:
        return (
            found["id"],
            int(found["published_version"]),
            spec["definition"]["documents"][0]["id"],
        )
    created = api.post("/workflows", json=spec)
    created.raise_for_status()
    body = created.json()
    published = api.post(
        f"/workflows/{body['id']}/publish", json={"expected_revision": body["revision"]}
    )
    published.raise_for_status()
    return body["id"], int(published.json()["version"]), spec["definition"]["documents"][0]["id"]


def credit_race(api: httpx.Client, image: Path, workflows: Path, run_id: str) -> dict[str, Any]:
    workflow_id, version, template_id = workflow(api, workflows / "invoice.json")
    before = available(api)
    if before >= 20:
        raise SystemExit(f"{before} credits available: not a race, give the account 5")
    cases = []
    for index in range(20):
        created = api.post(
            "/cases/with-files",
            data={"case": json.dumps({"external_ref": f"{run_id}-credit-{index}"})},
            files=[("files", (image.name, image.read_bytes(), "image/png"))],
        )
        created.raise_for_status()
        cases.append(created.json())

    def start(case: dict[str, Any]) -> Any:
        stage = {
            "kind": "idp_workflow",
            "workflow_id": workflow_id,
            "workflow_version": version,
            "documents": [{"artifact_id": case["artifacts"][0]["id"], "template_id": template_id}],
        }
        return lambda: api.post(f"/cases/{case['id']}/pipelines", json={"stages": [stage]})

    responses = at_once([start(case) for case in cases])
    during = available(api)
    accepted = [r.json()["id"] for r in responses if r.status_code == 202]
    cancels = [api.post(f"/pipelines/{p}/cancel").status_code for p in accepted]
    finals: dict[str, str] = {}
    deadline = time.monotonic() + 300
    while len(finals) < len(accepted) and time.monotonic() < deadline:
        for pipeline in accepted:
            if pipeline not in finals:
                status = api.get(f"/pipelines/{pipeline}").json().get("status")
                if status in FINAL:
                    finals[pipeline] = status
        time.sleep(3)
    return {
        "available_before": before,
        "responses": dict(Counter(str(r.status_code) for r in responses)),
        "refusals": sorted({r.text[:120] for r in responses if r.status_code != 202}),
        "available_after_admission": during,
        "cancel_http": cancels,
        "final_status": finals,
        "available_after_cancel": available(api),
    }


def new_task(maker: httpx.Client, run_id: str, name: str) -> dict[str, Any]:
    case = maker.post("/cases", json={"external_ref": f"{run_id}-{name}"})
    case.raise_for_status()
    task = maker.post(
        "/approvals", json={"case_id": case.json()["id"], "stage_name": f"race {name}"}
    )
    task.raise_for_status()
    return task.json()


def made_task(maker: httpx.Client, run_id: str, name: str) -> dict[str, Any]:
    task = new_task(maker, run_id, name)
    made = maker.post(f"/approvals/{task['id']}/make", json={"note": "race maker"})
    made.raise_for_status()
    return made.json()


def outcome(api: httpx.Client, task_id: str, responses: list[httpx.Response]) -> dict[str, Any]:
    final = api.get(f"/approvals/{task_id}").json()
    return {
        "http": [r.status_code for r in responses],
        "details": [None if r.status_code == 200 else r.text[:160] for r in responses],
        "final_status": final.get("status"),
        "checker": final.get("checker_sub"),
        "checker_note": final.get("checker_note"),
    }


def approval_races(
    maker: httpx.Client, checker: httpx.Client, checker2: httpx.Client, run_id: str
) -> dict[str, Any]:
    results: dict[str, Any] = {}

    def check(api: httpx.Client, task: dict[str, Any], decision: str, guard: bool) -> Any:
        body: dict[str, Any] = {"decision": decision, "note": f"race checker {decision}"}
        if guard:
            body["expected_updated_at"] = task["updated_at"]
        return lambda: api.post(f"/approvals/{task['id']}/check", json=body)

    for guard in (True, False):
        task = made_task(maker, run_id, f"double-click-{guard}")
        responses = at_once([check(checker, task, "approved", guard)] * 2)
        results[f"same checker twice, expected_updated_at={guard}"] = outcome(
            maker, task["id"], responses
        )
        task = made_task(maker, run_id, f"two-checkers-{guard}")
        responses = at_once(
            [check(checker, task, "approved", guard), check(checker2, task, "rejected", guard)]
        )
        results[f"two checkers approve vs reject, expected_updated_at={guard}"] = outcome(
            maker, task["id"], responses
        )
    task = new_task(maker, run_id, "two-makers")
    responses = at_once(
        [lambda: maker.post(f"/approvals/{task['id']}/make", json={"note": "maker 1"})] * 2
    )
    results["same maker twice"] = outcome(maker, task["id"], responses)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Concurrency races on staging.")
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--api-base", required=True)
    parser.add_argument("--workflows", type=Path, required=True)
    parser.add_argument("--build", default="")
    parser.add_argument("--credit-client", default="repody-tester-d")
    parser.add_argument("--only", choices=("credits", "approvals"))
    args = parser.parse_args()
    run_id = f"races-{int(time.time())}"
    image = args.manifest.parent / json.loads(args.manifest.read_text("utf-8"))["image"]
    operator = client(args.api_base, args.credit_client, secret(args.credit_client))
    maker = client(
        args.api_base, "repody-tester-b", secret("repody-tester-b", "REPODY_TESTER_B_SECRET")
    )
    checker = client(args.api_base, "repody-reviewer-b", secret("repody-reviewer-b"))
    checker2 = client(args.api_base, "repody-reviewer-b2", secret("repody-reviewer-b2"))
    credits = approvals = None
    if args.only != "approvals":
        log(f"{run_id}: credit race")
        credits = credit_race(operator, image, args.workflows, run_id)
    if args.only != "credits":
        log(f"{run_id}: approval races")
        approvals = approval_races(maker, checker, checker2, run_id)
    json.dump(
        {"run": run_id, "build": args.build, "credits": credits, "approvals": approvals},
        sys.stdout,
        indent=1,
    )
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
