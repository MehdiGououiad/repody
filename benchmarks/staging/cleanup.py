# ruff: noqa: T201 - the result goes to stdout
"""Cancel every unfinished pipeline of the two staging test accounts (docs/testing/end-to-end.md).

A run waiting for a reviewer holds one of the account's four workflow slots (F-004), so test runs
must not leave any behind. Run through run.sh: `benchmarks/staging/run.sh cleanup <any corpus>`.
Prints one JSON line per account: how many pipelines were cancelled.
"""

from __future__ import annotations

import argparse
import json
import os

import httpx

OPEN_CASES = ("open", "in_progress", "waiting_maker", "waiting_checker")
UNFINISHED = {"queued", "running", "waiting_approval"}


def token(client_id: str, secret: str) -> str:
    response = httpx.post(
        os.environ["REPODY_OIDC_TOKEN_URL"],
        data={"grant_type": "client_credentials", "client_id": client_id, "client_secret": secret},
        timeout=30,
    )
    response.raise_for_status()
    return response.json()["access_token"]


def cancel_unfinished(client: httpx.Client) -> dict[str, int]:
    cancelled = failed = 0
    for status in OPEN_CASES:
        offset = 0
        while True:
            page = client.get("/cases", params={"status": status, "limit": 100, "offset": offset})
            page.raise_for_status()
            items = page.json()["items"]
            for case in items:
                runs = client.get(f"/cases/{case['id']}/pipelines").json()
                for run in runs:
                    if run.get("status") in UNFINISHED:
                        done = client.post(f"/pipelines/{run['id']}/cancel")
                        cancelled += done.is_success
                        failed += not done.is_success
            if len(items) < 100:
                break
            offset += 100
    return {"cancelled": cancelled, "cancel_failed": failed}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", help="unused; run.sh passes a corpus")
    parser.add_argument("--api-base", required=True)
    parser.add_argument("--build", required=True)
    args = parser.parse_args()
    testers = {"repody-tester": os.environ["REPODY_OIDC_CLIENT_SECRET"]}
    if os.environ.get("REPODY_TESTER_B_SECRET"):
        testers["repody-tester-b"] = os.environ["REPODY_TESTER_B_SECRET"]
    for client_id, secret in testers.items():
        headers = {"Authorization": f"Bearer {token(client_id, secret)}"}
        with httpx.Client(
            base_url=args.api_base.rstrip("/"), headers=headers, timeout=60
        ) as client:
            print(json.dumps({"tester": client_id, **cancel_unfinished(client)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
