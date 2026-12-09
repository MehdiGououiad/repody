# ruff: noqa: T201 - a CLI (progress on stderr, record on stdout)
"""Runs waiting on a review must not hold their account's pipeline slots (F-004, PR #335).

No model is used: every pipeline is a lone Four-Eyes gate, so it starts, opens a review and waits.

1. Account B starts WAITING gated runs; all of them must reach waiting_approval. Before #335, the
   5th one stayed queued: the 4 waiting runs held every slot of the account.
2. Two more runs of B and one of account C must reach waiting_approval too.
3. One of B's first runs is made and approved: it must end done.
4. Every other run is cancelled, which closes its review (#334); the record lists what is still open.

Identities: repody-tester-b (Maker, REPODY_TESTER_B_SECRET), repody-reviewer-b (Checker),
repody-tester-c. Secrets come from the environment and are never printed.

    benchmarks/staging/run.sh slots benchmarks/corpus/.data/slots > benchmark-reports/slots.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

WAITING = 10
FINAL = {"done", "rejected", "failed", "cancelled"}
GATE = {"stages": [{"kind": "four_eyes_gate", "stage_name": "slots check"}]}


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
    )


def start(api: httpx.Client, ref: str) -> str:
    case = api.post("/cases", json={"external_ref": ref})
    case.raise_for_status()
    run = api.post(f"/cases/{case.json()['id']}/pipelines", json=GATE)
    run.raise_for_status()
    return str(run.json()["id"])


def wait_for(
    api: httpx.Client, ids: list[str], wanted: set[str], timeout: float
) -> dict[str, dict[str, Any]]:
    """Poll until every run is in one of the wanted states, or the timeout passes."""
    deadline = time.monotonic() + timeout
    runs: dict[str, dict[str, Any]] = {}
    while True:
        runs = {run_id: api.get(f"/pipelines/{run_id}").json() for run_id in ids}
        if all(run["status"] in wanted for run in runs.values()) or time.monotonic() > deadline:
            return runs
        time.sleep(3)


def summary(runs: dict[str, dict[str, Any]], started: float) -> dict[str, Any]:
    states: dict[str, int] = {}
    for run in runs.values():
        states[run["status"]] = states.get(run["status"], 0) + 1
    return {"states": states, "seconds": round(time.monotonic() - started, 1)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Waiting reviews and pipeline slots.")
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--api-base", required=True)
    parser.add_argument("--build", default="")
    args = parser.parse_args()
    run_id = f"slots-{int(time.time())}"
    maker = client(
        args.api_base, "repody-tester-b", secret("repody-tester-b", "REPODY_TESTER_B_SECRET")
    )
    checker = client(args.api_base, "repody-reviewer-b", secret("repody-reviewer-b"))
    other = client(args.api_base, "repody-tester-c", secret("repody-tester-c"))
    record: dict[str, Any] = {"run": run_id, "build": args.build}

    log(f"{run_id}: {WAITING} gated runs in account B")
    started = time.monotonic()
    first = [start(maker, f"{run_id}-b{i}") for i in range(WAITING)]
    runs = wait_for(maker, first, {"waiting_approval"}, timeout=180)
    record["b_waiting"] = summary(runs, started)

    log("two more in B, one in C")
    started = time.monotonic()
    more = [start(maker, f"{run_id}-b-more{i}") for i in range(2)]
    elsewhere = [start(other, f"{run_id}-c0")]
    record["b_after"] = summary(wait_for(maker, more, {"waiting_approval"}, timeout=120), started)
    record["c_after"] = summary(
        wait_for(other, elsewhere, {"waiting_approval"}, timeout=120), started
    )

    log("approve one of B's first runs")
    started = time.monotonic()
    approval = runs[first[0]]["latest_approval_id"]
    made = maker.post(f"/approvals/{approval}/make", json={"note": "slots check"})
    checked = checker.post(
        f"/approvals/{approval}/check", json={"decision": "approved", "note": "slots check"}
    )
    record["approve"] = {"make": made.status_code, "check": checked.status_code} | summary(
        wait_for(maker, first[:1], FINAL, timeout=180), started
    )

    log("cancel the rest")
    for api, ids in ((maker, first[1:] + more), (other, elsewhere)):
        for pipeline_id in ids:
            api.post(f"/pipelines/{pipeline_id}/cancel")
    started = time.monotonic()
    open_reviews = 0
    finals: dict[str, dict[str, Any]] = {}
    for api, ids in ((maker, first[1:] + more), (other, elsewhere)):
        ended = wait_for(api, ids, FINAL, timeout=120)
        finals |= ended
        for run in ended.values():
            if run.get("latest_approval_id"):
                review = api.get(f"/approvals/{run['latest_approval_id']}").json()
                open_reviews += review.get("status") in {
                    "waiting_maker",
                    "returned_to_maker",
                    "waiting_checker",
                }
    record["cancelled"] = summary(finals, started)
    record["reviews_left_open"] = open_reviews
    json.dump(record, sys.stdout, indent=1)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
