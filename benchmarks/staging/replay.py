# ruff: noqa: T201, S311 - a CLI (progress on stderr, record on stdout); random pauses, not security
"""Production-day replay on staging (docs/testing/end-to-end.md, section 9).

Replays benchmarks/corpus/.data/replay (build_replay.py): about 500 uploads at a steady rate over an
hour, spread over 3 accounts. Each upload goes in as a client's would (a case with its file and an IDP
pipeline, or a Fraud scan), then is followed to a final state. Meanwhile one reviewer per account works
the Four-Eyes queue: the account's operator signs as Maker after a human-like pause, the account's
reviewer decides as Checker (approves 9 in 10, rejects the rest). A reviewer that falls behind is part
of the test: waiting runs hold the account's pipeline slots.

Clients retry a refused upload (5xx, dropped connection, 429) as a real one would, and every refusal
is recorded with its time, so failures injected with chaos.sh line up with what clients saw.

Identities (client credentials, secrets never printed):
  a  repody-tester (REPODY_OIDC_CLIENT_SECRET)         reviewer repody-reviewer-a
  b  repody-tester-b (REPODY_TESTER_B_SECRET)          reviewer repody-reviewer-b
  c  repody-tester-c                                   reviewer repody-reviewer-c
  Secrets not in the environment are read from <secrets>/<client id> (replay_accounts.sh).

Runs through benchmarks/staging/run.sh replay.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

FINAL = {"done", "rejected", "failed", "cancelled"}
RETRYABLE = {429, 500, 502, 503, 504}
ACCOUNTS = {
    "a": ("repody-tester", "REPODY_OIDC_CLIENT_SECRET", "repody-reviewer-a"),
    "b": ("repody-tester-b", "REPODY_TESTER_B_SECRET", "repody-reviewer-b"),
    "c": ("repody-tester-c", "", "repody-reviewer-c"),
}
MIME = {".heic": "image/heic", ".bin": "application/octet-stream"}


def now() -> str:
    return datetime.now(UTC).strftime("%H:%M:%S")


def log(message: str) -> None:
    print(f"{now()} {message}", file=sys.stderr, flush=True)


class ClientAuth(httpx.Auth):
    """Client credentials, fetched again when the API answers 401 (the replay outlives a token)."""

    def __init__(self, client_id: str, secret: str, token_url: str) -> None:
        self._form = {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": secret,
        }
        self._url = token_url
        self._lock = threading.Lock()
        self._token = self._fetch()

    def _fetch(self) -> str:
        for attempt in range(10):  # Keycloak may be the service chaos.sh just killed
            try:
                response = httpx.post(self._url, data=self._form, timeout=15)
                response.raise_for_status()
                return response.json()["access_token"]
            except httpx.HTTPError:
                if attempt == 9:
                    raise
                time.sleep(6)
        raise AssertionError("unreachable")

    def auth_flow(self, request: httpx.Request):
        request.headers["Authorization"] = f"Bearer {self._token}"
        response = yield request
        if response.status_code == 401:
            with self._lock:
                self._token = self._fetch()
            request.headers["Authorization"] = f"Bearer {self._token}"
            yield request


class Recorder:
    """Every refused or failed request, with its time: the client's view of an outage."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def add(self, **event: Any) -> None:
        with self._lock:
            self.events.append({"at": now(), **event})


def call(
    api: httpx.Client, rec: Recorder, sample: str, method: str, url: str, **kwargs: Any
) -> httpx.Response:
    """One API call, retried as a careful client would: 10 tries over about 5 minutes."""
    response: httpx.Response | None = None
    for attempt in range(10):
        try:
            response = api.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            rec.add(sample=sample, call=f"{method} {url}", error=type(exc).__name__)
        else:
            if response.status_code not in RETRYABLE:
                return response
            rec.add(sample=sample, call=f"{method} {url}", status=response.status_code)
        time.sleep(60 if response is not None and response.status_code == 429 else 5 + 5 * attempt)
    if response is None:
        raise RuntimeError(f"{method} {url}: no answer after 10 tries")
    return response


def follow(
    api: httpx.Client, rec: Recorder, sample: str, url: str, timeout: float
) -> tuple[dict[str, Any], list[str]]:
    """Poll a pipeline or scan job until it is final; also the states it went through."""
    seen: list[str] = []
    deadline = time.monotonic() + timeout
    state: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = call(api, rec, sample, "GET", url)
        if response.status_code != 200:
            return {"status": f"http_{response.status_code}"}, seen
        state = response.json()
        if not seen or seen[-1] != state.get("status"):
            seen.append(str(state.get("status")))
        if state.get("status") in FINAL:
            return state, seen
        time.sleep(4)
    return {**state, "status": "timeout"}, seen


class Replay:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.root = args.manifest.parent
        self.manifest = json.loads(args.manifest.read_text("utf-8"))
        self.run_id = f"replay-{int(time.time())}"
        self.rec = Recorder()
        self.stop = threading.Event()
        self.reviews: list[dict[str, Any]] = []
        # Reviewers act only on this replay's cases: staging keeps older open tasks (F-022).
        self.cases: set[str] = set()
        self.review_lock = threading.Lock()
        token_url = os.environ["REPODY_OIDC_TOKEN_URL"]
        self.operators: dict[str, httpx.Client] = {}
        self.reviewers: dict[str, httpx.Client] = {}
        for account, (client_id, env, reviewer_id) in ACCOUNTS.items():
            self.operators[account] = self._client(
                client_id, self._secret(client_id, env), token_url
            )
            self.reviewers[account] = self._client(
                reviewer_id, self._secret(reviewer_id, ""), token_url
            )
        self.workflows: dict[tuple[str, str], tuple[str, int, str]] = {}

    def _secret(self, client_id: str, env: str) -> str:
        # run.sh passes each file of the server's .secrets folder as REPODY_SECRET_<CLIENT_ID>.
        for name in (env, "REPODY_SECRET_" + client_id.upper().replace("-", "_")):
            if name and os.environ.get(name):
                return os.environ[name].strip()
        return (self.args.secrets / client_id).read_text().strip()

    def _client(self, client_id: str, secret: str, token_url: str) -> httpx.Client:
        return httpx.Client(
            base_url=self.args.api_base.rstrip("/"),
            auth=ClientAuth(client_id, secret, token_url),
            timeout=120,
            trust_env=False,
            limits=httpx.Limits(max_connections=60, max_keepalive_connections=20),
        )

    # --- Setup ---

    def ensure_workflows(self) -> None:
        for account, api in self.operators.items():
            for name in ("invoice", "payslip", "bank_statement"):
                spec = json.loads((self.args.workflows / f"{name}.json").read_text("utf-8"))
                listed = api.get("/workflows", params={"limit": 100})
                listed.raise_for_status()
                found = next(
                    (
                        w
                        for w in listed.json()
                        if w.get("name") == spec["name"] and w.get("published_version")
                    ),
                    None,
                )
                if found:
                    workflow_id, version = found["id"], int(found["published_version"])
                else:
                    created = api.post("/workflows", json=spec)
                    created.raise_for_status()
                    body = created.json()
                    published = api.post(
                        f"/workflows/{body['id']}/publish",
                        json={"expected_revision": body["revision"]},
                    )
                    published.raise_for_status()
                    workflow_id, version = body["id"], int(published.json()["version"])
                self.workflows[account, name] = (
                    workflow_id,
                    version,
                    spec["definition"]["documents"][0]["id"],
                )

    # --- One upload ---

    def run_sample(self, sample: dict[str, Any]) -> dict[str, Any]:
        started = time.monotonic()
        base = {
            k: sample.get(k)
            for k in (
                "id",
                "account",
                "kind",
                "category",
                "set",
                "origin",
                "mistake",
                "label",
                "expect",
                "workflow",
            )
        }
        base["started"] = now()
        try:
            if sample["kind"] == "idp":
                result = self.run_idp(sample)
                if sample.get("mistake") == "duplicate-upload":
                    result["duplicate"] = self.run_idp(sample)
            else:
                result = self.run_fraud(sample)
        except Exception as exc:  # noqa: BLE001 - recorded on the sample, the replay goes on
            result: dict[str, Any] = {"status": "harness_error", "error": repr(exc)[:300]}
        result["seconds"] = round(time.monotonic() - started, 1)
        log(
            f"{sample['id']} {sample['account']} {sample['kind']}/{sample['category']}: {result.get('status')}"
        )
        return {**base, **result}

    def _file(self, sample: dict[str, Any]) -> tuple[str, bytes, str]:
        path = self.root / sample["path"]
        mime = (
            MIME.get(path.suffix)
            or mimetypes.guess_type(sample["filename"])[0]
            or "application/octet-stream"
        )
        return sample["filename"], path.read_bytes(), mime

    def run_idp(self, sample: dict[str, Any]) -> dict[str, Any]:
        api, account = self.operators[sample["account"]], sample["account"]
        workflow_id, version, template_id = self.workflows[account, sample["workflow"]]
        created = call(
            api,
            self.rec,
            sample["id"],
            "POST",
            "/cases/with-files",
            data={"case": json.dumps({"external_ref": f"{self.run_id}-{sample['id']}"})},
            files=[("files", self._file(sample))],
        )
        if created.status_code != 201:
            return {"status": "refused", "http": created.status_code, "detail": created.text[:300]}
        case = created.json()
        self.cases.add(case["id"])
        stage = {
            "kind": "idp_workflow",
            "workflow_id": workflow_id,
            "workflow_version": version,
            "documents": [{"artifact_id": case["artifacts"][0]["id"], "template_id": template_id}],
        }
        started = call(
            api,
            self.rec,
            sample["id"],
            "POST",
            f"/cases/{case['id']}/pipelines",
            json={"stages": [stage]},
        )
        if started.status_code != 202:
            return {
                "status": "refused",
                "case": case["id"],
                "http": started.status_code,
                "detail": started.text[:300],
            }
        pipeline = started.json()["id"]
        if self.args.no_follow:
            return {"case": case["id"], "pipeline": pipeline, "status": "submitted"}
        state, seen = follow(
            api, self.rec, sample["id"], f"/pipelines/{pipeline}", self.args.timeout
        )
        result = {
            "case": case["id"],
            "pipeline": pipeline,
            "status": state.get("status"),
            "seen": seen,
            "error": state.get("error"),
        }
        idp = next(
            (s for s in state.get("stage_results") or [] if "idp" in s.get("stage_kind", "")), None
        )
        if idp:
            output = idp.get("output") or {}
            result["stage_status"] = idp.get("status")
            result["rule_counts"] = output.get("rule_counts")
            docs = output.get("documents") or []
            report_id = ((docs[0].get("report") or {}).get("artifact_id")) if docs else None
            if report_id:
                report = call(
                    api, self.rec, sample["id"], "GET", f"/cases/{case['id']}/artifacts/{report_id}"
                )
                if report.status_code == 200:
                    body = report.json()
                    raw = body.get("fields") or {}
                    result["fields"] = (
                        raw
                        if isinstance(raw, dict)
                        else {f.get("key"): f.get("value") for f in raw}
                    )
                    meta = body.get("meta") or {}
                    result["flagged"] = sorted(
                        key
                        for key, check in (body.get("checks") or {}).items()
                        if check["status"] != "confirmed"
                    )
                    result["extraction_error"] = meta.get("error")
        return result

    def run_fraud(self, sample: dict[str, Any]) -> dict[str, Any]:
        api = self.operators[sample["account"]]
        key = f"{self.run_id}-{sample['id']}"
        form = {"document_type": sample["document_type"], "locale": sample.get("locale") or "fr"}

        def submit() -> httpx.Response:
            return call(
                api,
                self.rec,
                sample["id"],
                "POST",
                "/fraud/scans",
                headers={"Idempotency-Key": key},
                data=form,
                files={"files": self._file(sample)},
            )

        response = submit()
        if response.status_code != 202:
            return {
                "status": "refused",
                "http": response.status_code,
                "detail": response.text[:300],
            }
        job = response.json()
        self.cases.add(job["case_id"])
        result: dict[str, Any] = {
            "job": job["id"],
            "case": job["case_id"],
            "pipeline": job.get("pipeline_id"),
        }
        if sample.get("mistake") == "duplicate-same-key":
            time.sleep(20)  # the user clicks "send" again
            again = submit()
            result["duplicate"] = {
                "http": again.status_code,
                "same_job": again.status_code == 202 and again.json()["id"] == job["id"],
            }
        state, seen = follow(
            api, self.rec, sample["id"], f"/fraud/scans/{job['id']}", self.args.timeout
        )
        result.update(status=state.get("status"), seen=seen, error=state.get("error"))
        if state.get("analysis_id"):
            analysis = call(
                api, self.rec, sample["id"], "GET", f"/fraud/analyses/{state['analysis_id']}"
            )
            if analysis.status_code == 200:
                body = analysis.json()
                result["decision"] = body.get("decision_band")
                result["risk_score"] = body.get("risk_score")
                result["codes"] = sorted({f.get("code") for f in body.get("findings") or []})
        return result

    # --- Reviewers ---

    def review_loop(self, account: str) -> None:
        operator, reviewer = self.operators[account], self.reviewers[account]
        rng = random.Random(f"{self.run_id}-{account}")
        first_seen: dict[str, float] = {}
        while not self.stop.is_set():
            try:
                for status, api, step in (
                    ("waiting_maker", operator, "make"),
                    ("waiting_checker", reviewer, "check"),
                ):
                    listed = reviewer.get("/approvals", params={"status": status, "limit": 100})
                    if listed.status_code != 200:
                        self.rec.add(
                            sample=f"reviewer-{account}",
                            call=f"GET /approvals {status}",
                            status=listed.status_code,
                        )
                        continue
                    for task in listed.json().get("items", []):
                        if task.get("case_id") not in self.cases:
                            continue
                        key = f"{task['id']}:{step}"
                        first = first_seen.setdefault(key, time.monotonic())
                        pause = rng.uniform(*self.args.review_pause)
                        if time.monotonic() - first < pause:
                            continue
                        self._act(account, api, task, step, rng, first)
            except httpx.HTTPError as exc:
                self.rec.add(
                    sample=f"reviewer-{account}", call="review loop", error=type(exc).__name__
                )
            self.stop.wait(5)

    def _act(
        self,
        account: str,
        api: httpx.Client,
        task: dict[str, Any],
        step: str,
        rng: random.Random,
        first: float,
    ) -> None:
        if step == "make":
            body: dict[str, Any] = {"note": "replay maker"}
        else:
            decision = "approved" if rng.random() < 0.9 else "rejected"
            body = {
                "decision": decision,
                "note": "replay checker",
                "expected_updated_at": task.get("updated_at"),
            }
        response = api.post(f"/approvals/{task['id']}/{step}", json=body)
        with self.review_lock:
            self.reviews.append(
                {
                    "at": now(),
                    "account": account,
                    "approval": task["id"],
                    "case": task.get("case_id"),
                    "step": step,
                    "decision": body.get("decision"),
                    "http": response.status_code,
                    "waited": round(time.monotonic() - first, 1),
                    "detail": None if response.status_code == 200 else response.text[:200],
                }
            )

    # --- The day ---

    def run(self) -> dict[str, Any]:
        self.ensure_workflows()
        samples = self.manifest["samples"]
        if self.args.limit:
            samples = samples[: self.args.limit]
        reviewers = [
            threading.Thread(target=self.review_loop, args=(a,), daemon=True) for a in ACCOUNTS
        ]
        for thread in reviewers:
            thread.start()
        speed = self.args.speed
        log(f"{self.run_id}: {len(samples)} uploads over {samples[-1]['at'] / speed:.0f} s")
        start = time.monotonic()
        with ThreadPoolExecutor(max_workers=self.args.workers) as pool:
            futures = []
            for sample in samples:
                delay = start + sample["at"] / speed - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                futures.append(pool.submit(self.run_sample, sample))
            results = [f.result() for f in futures]
        self.stop.set()
        for thread in reviewers:
            thread.join(timeout=30)
        return {
            "run": self.run_id,
            "build": self.args.build,
            "started": datetime.fromtimestamp(
                time.time() - (time.monotonic() - start), UTC
            ).isoformat(),
            "finished": datetime.now(UTC).isoformat(),
            "samples": results,
            "reviews": self.reviews,
            "client_errors": self.rec.events,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="Production-day replay on staging.")
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--api-base", required=True)
    parser.add_argument("--workflows", type=Path, required=True)
    parser.add_argument("--build", required=True)
    parser.add_argument("--secrets", type=Path, default=Path("/work/.secrets"))
    parser.add_argument("--limit", type=int, default=0, help="First N uploads (a dry run)")
    parser.add_argument("--speed", type=float, default=1.0, help="Replay faster than real time")
    parser.add_argument("--workers", type=int, default=64)
    parser.add_argument("--timeout", type=float, default=2700, help="Seconds to follow one upload")
    parser.add_argument(
        "--no-follow",
        action="store_true",
        help="Submit only (open-loop load): read the outcome from the database afterwards",
    )
    parser.add_argument(
        "--review-pause", type=float, nargs=2, default=(20.0, 90.0), metavar=("MIN", "MAX")
    )
    args = parser.parse_args()
    record = Replay(args).run()
    json.dump(record, sys.stdout, indent=1, ensure_ascii=False, default=str)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
