# ruff: noqa: T201 - a CLI report
"""Score the extraction code of this checkout, without Core, Hatchet or S3 (docs/EXTRACTION.md).

    uv run python benchmarks/idp/local.py benchmarks/corpus/.data/generated/manifest.json \
        --only generated/fr-statement > before.json

It calls ``repody_idp.extraction`` as the worker does, with the model server of ``IDP_INFERENCE_*``,
and scores the answers like evaluate.py. Use it to compare two versions of the code before a merge;
evaluate.py stays the end-to-end test.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

import structlog
from evaluate import score, summarize

from repody_common.document_templates import DocumentDef
from repody_idp.extraction.pipeline import extract

WORKFLOWS = Path(__file__).parent / "workflows"


def template(workflow: str) -> DocumentDef:
    spec = json.loads((WORKFLOWS / f"{workflow}.json").read_text("utf-8"))
    return DocumentDef.model_validate(spec["definition"]["documents"][0])


async def run_one(root: Path, sample: dict[str, Any], slots: asyncio.Semaphore) -> dict[str, Any]:
    result = {k: sample[k] for k in ("id", "set", "variant")}
    async with slots:
        started = time.monotonic()
        try:
            report = await extract(
                template(sample["workflow"]),
                (root / sample["path"]).read_bytes(),
                locale=sample["locale"],
            )
        except Exception as exc:  # noqa: BLE001 - one unreadable document must not end the run
            return {**result, "status": "failed", "error": repr(exc)[:300]}
    flagged = report.unconfirmed
    scores = score(sample["expected"], report.fields, set(flagged))
    bad = sum(row["outcome"] != "correct" for row in scores)
    print(f"{sample['id']}: {bad} of {len(scores)} not right", file=sys.stderr, flush=True)
    return {
        **result,
        "status": "done",
        "stage_status": "warning" if flagged or report.meta.error else "passed",
        "seconds": round(time.monotonic() - started, 1),
        "error": report.meta.error,
        "flagged": flagged,
        "fields": report.fields,
        "scores": scores,
    }


async def main() -> int:
    # The report goes to stdout, the worker's log lines must not.
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(sys.stderr))
    parser = argparse.ArgumentParser(description="Score this checkout's extraction code.")
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--only", default="", help="Comma-separated sets, variants or sample ids")
    parser.add_argument("--limit", type=int, default=0, help="First N samples of each set")
    parser.add_argument("--concurrency", type=int, default=2)
    args = parser.parse_args()

    samples = json.loads(args.manifest.read_text("utf-8"))["samples"]
    if wanted := set(filter(None, args.only.split(","))):
        samples = [s for s in samples if wanted & {s["set"], s["variant"], s["id"]}]
    if args.limit:
        by_set: dict[str, list[dict[str, Any]]] = {}
        for sample in samples:
            by_set.setdefault(sample["set"], []).append(sample)
        samples = [s for group in by_set.values() for s in group[: args.limit]]
    slots = asyncio.Semaphore(args.concurrency)
    results = await asyncio.gather(*(run_one(args.manifest.parent, s, slots) for s in samples))
    report = {
        "overall": summarize(results),
        "by_set": {
            name: summarize([r for r in results if r["set"] == name])
            for name in sorted({r["set"] for r in results})
        },
        "samples": results,
    }
    json.dump(report, sys.stdout, indent=1, ensure_ascii=False, default=str)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
