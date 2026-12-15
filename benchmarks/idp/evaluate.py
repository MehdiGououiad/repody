# ruff: noqa: T201, RUF001, RUF002 - a CLI report; Arabic digits and separators are intended
"""Score IDP end to end through Core's API (docs/testing/end-to-end.md, section 2).

Each document is uploaded as a case and extracted by a pipeline with the frozen workflow its sample
names (benchmarks/idp/workflows/), exactly as a client's would be. Every labelled field is scored:

- correct / wrong / missing (nothing read) / invented (a value where the document prints none, or a
  row it does not have). Rows are paired in the printed order, so one lost row counts as one;
- flagged: the value was not found in the printed text, so a reviewer sees it;
- a **silent error** is a wrong value that was not flagged, and it is worst when the run passed
  with no review at all.

Runs on staging through benchmarks/staging/run.sh, which signs in as the tester account.
"""

from __future__ import annotations

import argparse
import difflib
import json
import mimetypes
import os
import re
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx

TERMINAL = {"done", "rejected", "failed", "cancelled", "waiting_approval"}
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_ARABIC_SEPARATORS = str.maketrans({"٫": ".", "٬": ","})
NUMBER_FIELDS = {
    "subtotal",
    "tax_amount",
    "total",
    "quantity",
    "unit_price",
    "line_total",
    "gross_pay",
    "tax",
    "other_deductions",
    "net_pay",
    "ytd_gross",
    "ytd_net",
    "opening_balance",
    "closing_balance",
    "total_debits",
    "total_credits",
    "debit",
    "credit",
}
DATE_FIELDS = {"date", "issue_date", "due_date", "period_start", "period_end"}
ID_FIELDS = {"invoice_number", "seller_tax_id", "seller_iban", "iban", "employee_id", "currency"}


class TesterAuth(httpx.Auth):
    """Client credentials, fetched again when the API answers 401 (a long run outlives a token)."""

    def __init__(self) -> None:
        self._form = {
            "grant_type": "client_credentials",
            "client_id": os.environ.get("REPODY_OIDC_CLIENT_ID", "repody-tester"),
            "client_secret": os.environ["REPODY_OIDC_CLIENT_SECRET"],
        }
        self._token = self._fetch()

    def _fetch(self) -> str:
        response = httpx.post(os.environ["REPODY_OIDC_TOKEN_URL"], data=self._form, timeout=15)
        response.raise_for_status()
        return response.json()["access_token"]

    def auth_flow(self, request: httpx.Request):
        request.headers["Authorization"] = f"Bearer {self._token}"
        response = yield request
        if response.status_code == 401:
            self._token = self._fetch()
            request.headers["Authorization"] = f"Bearer {self._token}"
            yield request


# --- Normalising and comparing values ---


def _text(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value)).translate(_DIGITS).strip()


def number(value: Any) -> Decimal | None:
    """A printed amount as a number: `1 234,56`, `1,234.56`, `۱٬۲۳۴٫۵۶`, `-60.000`, `12.5`."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float | Decimal):
        return Decimal(str(value))
    text = re.sub(r"[^\d.,\-]", "", _text(value).translate(_ARABIC_SEPARATORS))
    if not re.search(r"\d", text):
        return None
    if "," in text and "." in text:
        decimal_mark = "," if text.rfind(",") > text.rfind(".") else "."
    elif "," in text:
        decimal_mark = "," if len(text) - text.rfind(",") - 1 in (1, 2) else ""
    else:
        decimal_mark = "." if text.count(".") == 1 and len(text) - text.rfind(".") - 1 != 3 else ""
    thousands = {".", ","} - {decimal_mark}
    for mark in thousands:
        text = text.replace(mark, "")
    if decimal_mark == ",":
        text = text.replace(",", ".")
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def iso_date(value: Any) -> str | None:
    text = _text(value)
    if match := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text):
        year, month, day = map(int, match.groups())
    elif match := re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})", text):
        day, month, year = map(int, match.groups())  # day first, as printed in FR/AR
    else:
        return None
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _compact(value: Any) -> str:
    return re.sub(r"[\s\-./]", "", _text(value)).upper()


def _words(value: Any) -> str:
    text = re.sub(r"[^\w\s]", " ", _text(value).casefold())
    return re.sub(r"\s+", " ", text).strip()


def matches(field: str, got: Any, accepted: list[Any]) -> bool:
    """`got` equals one accepted spelling once both are normalised for the field's kind."""
    leaf = field.rsplit(".", 1)[-1]
    if leaf in NUMBER_FIELDS:
        value = number(got)
        return value is not None and any(
            (want := number(a)) is not None and abs(value - want) < Decimal("0.005")
            for a in accepted
        )
    if leaf in DATE_FIELDS:
        value = iso_date(got)
        return value is not None and any(iso_date(a) == value for a in accepted)
    if leaf in ID_FIELDS:
        return any(_compact(got) == _compact(a) for a in accepted)
    value = _words(got)
    return any(difflib.SequenceMatcher(None, value, _words(a)).ratio() >= 0.9 for a in accepted)


def unconfirmed(report: dict[str, Any]) -> list[str]:
    """Keys of the values a reviewer must look at, such as `total` or `line_items[0].total`."""
    checks = report.get("checks") or {}
    return sorted(key for key, check in checks.items() if check["status"] != "confirmed")


def _right_cells(column_values: dict[str, list[Any]], row: Any) -> int:
    """How many cells of ``row`` are right, an empty one included."""
    if not isinstance(row, dict):
        return 0
    return sum(
        matches(column, row.get(column), accepted)
        if accepted
        else row.get(column) in (None, "", [])
        for column, accepted in column_values.items()
    )


def pair_rows(
    want: list[dict[str, list[Any]]], got: list[Any]
) -> list[tuple[int | None, int | None]]:
    """Pair printed and returned rows in order, for the most right cells (global alignment)."""
    start = 0
    while start < min(len(want), len(got)) and _right_cells(want[start], got[start]) == len(
        want[start]
    ):
        start += 1
    rest_want, rest_got = want[start:], got[start:]
    width, height = len(rest_got) + 1, len(rest_want) + 1
    best = [[0] * width for _ in range(height)]
    cells = [[_right_cells(w, g) for g in rest_got] for w in rest_want]
    for i in range(height - 2, -1, -1):
        for j in range(width - 2, -1, -1):
            best[i][j] = max(cells[i][j] + best[i + 1][j + 1], best[i + 1][j], best[i][j + 1])
    pairs: list[tuple[int | None, int | None]] = [(n, n) for n in range(start)]
    i = j = 0
    while i < height - 1 and j < width - 1:
        if best[i][j] == cells[i][j] + best[i + 1][j + 1]:
            pairs.append((start + i, start + j))
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            pairs.append((start + i, None))
            i += 1
        else:
            pairs.append((None, start + j))
            j += 1
    pairs += [(start + n, None) for n in range(i, height - 1)]
    pairs += [(None, start + n) for n in range(j, width - 1)]
    return pairs


def score(expected: dict[str, Any], fields: dict[str, Any], flagged: set[str]) -> list[dict]:
    """One row per labelled field, per cell for a table such as `line_items`."""
    rows: list[dict[str, Any]] = []

    def one(key: str, accepted: list[Any], got: Any, check_key: str) -> None:
        empty = got in (None, "", [])
        if not accepted:
            if empty:
                return
            outcome = "invented"
        else:
            outcome = "missing" if empty else "correct" if matches(key, got, accepted) else "wrong"
        rows.append(
            {
                "field": key,
                "outcome": outcome,
                "flagged": check_key in flagged,
                "got": got,
                "expected": accepted[0] if accepted else None,
            }
        )

    for key, want in expected.items():
        if not (want and isinstance(want[0], dict)):
            one(key, want, fields.get(key), key)
            continue
        value = fields.get(key)
        got_rows: list[Any] = value if isinstance(value, list) else []
        for wanted, returned in pair_rows(want, got_rows):
            if wanted is None:
                rows.append(
                    {
                        "field": f"{key}.extra_row",
                        "outcome": "invented",
                        "flagged": any(name.startswith(f"{key}[{returned}].") for name in flagged),
                    }
                )
                continue
            row = got_rows[returned] if returned is not None else None
            row = row if isinstance(row, dict) else {}
            for column, accepted in want[wanted].items():
                one(f"{key}.{column}", accepted, row.get(column), f"{key}[{returned}].{column}")
    return rows


# --- Talking to Core ---


def _ok(response: httpx.Response, *codes: int) -> Any:
    if response.status_code not in codes:
        raise RuntimeError(
            f"{response.request.method} {response.request.url.path}: HTTP {response.status_code}"
        )
    return response.json()


def ensure_workflow(api: httpx.Client, spec: dict[str, Any]) -> tuple[str, int]:
    """The published workflow named in `spec`, created and published the first time."""
    for wf in _ok(api.get("/workflows", params={"limit": 100}), 200):
        if wf.get("name") == spec["name"] and wf.get("published_version"):
            return wf["id"], int(wf["published_version"])
    created = _ok(api.post("/workflows", json=spec), 201)
    published = _ok(
        api.post(
            f"/workflows/{created['id']}/publish", json={"expected_revision": created["revision"]}
        ),
        200,
    )
    return created["id"], int(published["version"])


def run_one(
    api: httpx.Client,
    root: Path,
    sample: dict[str, Any],
    workflow: tuple[str, int, str],
    run_id: str,
    timeout: float,
) -> dict[str, Any]:
    workflow_id, version, template_id = workflow
    path = root / sample["path"]
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    started = time.monotonic()
    case = _ok(
        api.post(
            "/cases/with-files",
            data={"case": json.dumps({"external_ref": f"idp-{run_id}-{sample['id']}"})},
            files=[("files", (path.name, path.read_bytes(), mime))],
        ),
        201,
    )
    stage = {
        "kind": "idp_workflow",
        "workflow_id": workflow_id,
        "workflow_version": version,
        "documents": [{"artifact_id": case["artifacts"][0]["id"], "template_id": template_id}],
    }
    pipeline = _ok(api.post(f"/cases/{case['id']}/pipelines", json={"stages": [stage]}), 202)
    deadline = time.monotonic() + timeout
    while True:
        state = _ok(api.get(f"/pipelines/{pipeline['id']}"), 200)
        if state.get("status") in TERMINAL or time.monotonic() > deadline:
            break
        time.sleep(3)
    try:
        return _collect(api, case["id"], pipeline["id"], state, started)
    finally:
        if state.get("status") not in TERMINAL - {"waiting_approval"}:
            # A run waiting on a reviewer (or still going after the timeout) keeps one of the
            # account's pipeline slots: it counts as running against the account's concurrency.
            api.post(f"/pipelines/{pipeline['id']}/cancel")


def _collect(
    api: httpx.Client, case_id: str, pipeline_id: str, state: dict[str, Any], started: float
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "pipeline": pipeline_id,
        "status": state.get("status"),
        "error": state.get("error"),
        "seconds": round(time.monotonic() - started, 1),
    }
    stages = state.get("stage_results") or []
    idp = next((s for s in stages if "idp" in s.get("stage_kind", "")), None)
    if idp is None:
        return result
    result["stage_status"] = idp.get("status")
    output = idp.get("output") or {}
    result["rule_counts"] = output.get("rule_counts") or {}
    rule_report = (output.get("rule_report") or {}).get("artifact_id")
    if rule_report:
        # Never lose a scored extraction to this extra read.
        try:
            rules = _ok(api.get(f"/cases/{case_id}/artifacts/{rule_report}"), 200)
            result["rules"] = {
                r.get("rule_id") or r.get("ruleId"): r.get("status") for r in rules["results"]
            }
        except Exception as exc:  # noqa: BLE001 - recorded on the sample
            result["rules_error"] = repr(exc)[:300]
    docs = output.get("documents") or []
    report_id = ((docs[0].get("report") or {}).get("artifact_id")) if docs else None
    if not report_id:
        return result
    report = _ok(api.get(f"/cases/{case_id}/artifacts/{report_id}"), 200)
    raw = report.get("fields") or {}
    fields = raw if isinstance(raw, dict) else {f.get("key"): f.get("value") for f in raw}
    meta = report.get("meta") or {}
    result.update(
        fields=fields,
        flagged=unconfirmed(report),
        extraction_error=meta.get("error"),
        checks=report.get("checks") or {},
        extraction_ms=meta.get("extractionMs"),
    )
    return result


def summarize(samples: list[dict[str, Any]]) -> dict[str, Any]:
    rows = [r for s in samples for r in s.get("scores", [])]
    count = len(rows)

    def share(predicate: Any) -> dict[str, Any]:
        n = sum(1 for r in rows if predicate(r))
        return {"count": n, "of": count, "rate": round(n / count, 4) if count else None}

    passed = [s for s in samples if s.get("stage_status") == "passed"]
    return {
        "documents": len(samples),
        "runs": {
            status: sum(1 for s in samples if s.get("status") == status)
            for status in sorted({str(s.get("status")) for s in samples})
        },
        "stage": {
            status: sum(1 for s in samples if s.get("stage_status") == status)
            for status in sorted({str(s.get("stage_status")) for s in samples})
        },
        "fields": count,
        "correct": share(lambda r: r["outcome"] == "correct"),
        "wrong": share(lambda r: r["outcome"] == "wrong"),
        "missing": share(lambda r: r["outcome"] == "missing"),
        "invented": share(lambda r: r["outcome"] == "invented"),
        "wrong_flagged": share(lambda r: r["outcome"] == "wrong" and r["flagged"]),
        "silent_errors": share(lambda r: r["outcome"] != "correct" and not r["flagged"]),
        "silent_errors_in_passed_runs": sum(
            1
            for s in passed
            for r in s.get("scores", [])
            if r["outcome"] != "correct" and not r["flagged"]
        ),
        "right_values_flagged": share(lambda r: r["outcome"] == "correct" and r["flagged"]),
        # documents whose printed figures do not add up, and whether a rule caught them
        "arithmetic_errors_caught": _caught(samples, True),
        "rule_false_alarms": _caught(samples, False),
        "seconds_p50": _percentile([s["seconds"] for s in samples if "seconds" in s], 0.5),
        "seconds_p95": _percentile([s["seconds"] for s in samples if "seconds" in s], 0.95),
    }


def _caught(samples: list[dict[str, Any]], arithmetic_error: bool) -> dict[str, Any]:
    group = [
        s
        for s in samples
        if bool(s.get("arithmetic_error")) == arithmetic_error
        and "rules" in s
        and not s.get("total_adjusted")  # discount or shipping: total = subtotal + tax fails
    ]
    n = sum(1 for s in group if "failed" in s["rules"].values())
    return {"count": n, "of": len(group), "rate": round(n / len(group), 4) if group else None}


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def main() -> int:
    parser = argparse.ArgumentParser(description="Score IDP end to end through Core's API.")
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--api-base", required=True, help="Core API, e.g. http://core-api:8000/v1")
    parser.add_argument("--workflows", type=Path, required=True, help="Folder of workflow JSONs")
    parser.add_argument("--build", required=True)
    parser.add_argument("--only", default="", help="Comma-separated sets or sample ids")
    parser.add_argument("--limit", type=int, default=0, help="First N samples after --only")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=900, help="Seconds per document")
    args = parser.parse_args()

    samples = json.loads(args.manifest.read_text("utf-8"))["samples"]
    if args.only:
        wanted = set(args.only.split(","))
        samples = [s for s in samples if s["set"] in wanted or s["id"] in wanted]
    if args.limit:
        samples = samples[: args.limit]
    run_id = f"{int(time.time())}"
    with httpx.Client(
        base_url=args.api_base.rstrip("/"), auth=TesterAuth(), timeout=120, trust_env=False
    ) as api:
        workflows = {}
        for name in sorted({s["workflow"] for s in samples}):
            spec = json.loads((args.workflows / f"{name}.json").read_text("utf-8"))
            workflow_id, version = ensure_workflow(api, spec)
            workflows[name] = (workflow_id, version, spec["definition"]["documents"][0]["id"])

        def task(sample: dict[str, Any]) -> dict[str, Any]:
            base = {k: sample[k] for k in ("id", "set", "workflow", "locale", "variant")}
            base["arithmetic_error"] = sample.get("arithmetic_error", False)
            base["total_adjusted"] = sample.get("total_adjusted", False)
            try:
                result = run_one(
                    api,
                    args.manifest.parent,
                    sample,
                    workflows[sample["workflow"]],
                    run_id,
                    args.timeout,
                )
            except (httpx.HTTPError, RuntimeError) as exc:
                return {**base, "status": "harness_error", "error": str(exc)[:300]}
            if "fields" in result:
                result["scores"] = score(
                    sample["expected"], result["fields"], set(result["flagged"])
                )
            print(
                f"{sample['id']}: {result.get('stage_status') or result.get('status')}",
                file=sys.stderr,
                flush=True,
            )
            return {**base, **result}

        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            results = list(pool.map(task, samples))

    by_set = {
        name: summarize([r for r in results if r["set"] == name])
        for name in sorted({r["set"] for r in results})
    }
    json.dump(
        {"build": args.build, "overall": summarize(results), "by_set": by_set, "samples": results},
        sys.stdout,
        indent=2,
        ensure_ascii=False,
        default=str,
    )
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
