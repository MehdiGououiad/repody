# ruff: noqa: T201 - a CLI
"""A pipeline-load manifest for replay.py --no-follow (docs/testing/end-to-end.md, section 8).

Takes the payslip PDFs of the replay corpus (build_replay.py) and schedules RATE uploads a second for
SECONDS, round-robin over accounts a, b and c, all on the payslip workflow, which model_stub.py
answers with figures that pass its rule.

    uv run --project benchmarks/corpus python benchmarks/corpus/build_load.py \\
        benchmarks/corpus/.data/replay benchmarks/corpus/.data/load-1x --rate 1.7 --seconds 300
"""

import argparse
import json
import shutil
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("replay", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--rate", type=float, required=True, help="Uploads per second")
    parser.add_argument("--seconds", type=int, default=300)
    args = parser.parse_args()
    replay = json.loads((args.replay / "manifest.json").read_text("utf-8"))["samples"]
    payslips = [s for s in replay if s["set"] == "payslips" and s["path"].endswith(".pdf")]
    (args.out / "files").mkdir(parents=True, exist_ok=True)
    for sample in payslips:
        shutil.copyfile(args.replay / sample["path"], args.out / sample["path"])
    count = int(args.rate * args.seconds)
    samples = []
    for index in range(count):
        source = payslips[index % len(payslips)]
        samples.append(
            {
                "id": f"l{index:05d}",
                "path": source["path"],
                "filename": source["filename"],
                "account": "abc"[index % 3],
                "at": round(index / args.rate, 3),
                "kind": "idp",
                "category": "genuine",
                "workflow": "payslip",
                "set": "load",
                "origin": source["origin"],
            }
        )
    manifest = {"rate": args.rate, "seconds": args.seconds, "samples": samples}
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=1), "utf-8")
    print(f"{count} uploads over {args.seconds} s ({args.rate}/s) from {len(payslips)} payslips")


if __name__ == "__main__":
    main()
