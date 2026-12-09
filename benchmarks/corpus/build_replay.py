# ruff: noqa: T201, S311 - a CLI that reports what it wrote; seeded randomness, not security
"""Build the production-day replay: about 500 uploads over an hour (docs/testing/end-to-end.md, section 9).

    uv run --with pillow-heif python benchmarks/corpus/build_replay.py benchmarks/corpus/.data

Reads the corpora already built under .data (generated, idp, fraud-run2, hostile) and writes
.data/replay/manifest.json and .data/replay/files/. The mix:

- 70 % hard genuine documents: IDP (generated FR/MA, Arabic, French invoices, payslips) and Fraud
  (generated genuine and real-world genuine PDFs);
- 15 % tampered (Fraud): every generated forgery method and real-world forged PDFs;
- 5 % hostile files (half through IDP, half through Fraud);
- 10 % user mistakes: the wrong workflow, duplicates, a password-protected PDF, HEIC photos, blank
  scans, two documents in one file.

Each item gets an account (a, b or c, in turn), a start second (a steady rate over the hour, in a
seeded random order) and what is expected of it. The same seed gives the same replay.
"""

from __future__ import annotations

import argparse
import io
import json
import random
import shutil
from pathlib import Path
from typing import Any

SEED = 20261209
SECONDS = 3600


def _load(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["samples"] if isinstance(data, dict) else data


def _pick(rng: random.Random, items: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    return rng.sample(items, min(count, len(items)))


def _idp(
    sample: dict[str, Any], root: Path, category: str = "genuine", **extra: Any
) -> dict[str, Any]:
    return {
        "kind": "idp",
        "category": category,
        "source": str(root / sample["path"]),
        "workflow": sample["workflow"],
        "set": sample["set"],
        "expected": sample.get("expected") or {},
        "origin": sample["id"],
        **extra,
    }


def _fraud(sample: dict[str, Any], root: Path, category: str, **extra: Any) -> dict[str, Any]:
    return {
        "kind": "fraud",
        "category": category,
        "source": str(root / sample["path"]),
        "document_type": sample["document_type"],
        "locale": sample.get("locale"),
        "label": sample["label"],
        "set": sample["variant"],
        "origin": sample["id"],
        **extra,
    }


def _blank_pdf(noisy: bool, seed: int) -> bytes:
    from PIL import Image, ImageFilter

    rng = random.Random(seed)
    page = Image.new("L", (1240, 1754), 255)
    if noisy:  # a scanner's grey speckle and a darker edge, nothing written
        pixels = page.load()
        if pixels is None:
            raise RuntimeError("Pillow returned no pixel access")
        for _ in range(6000):
            pixels[rng.randrange(1240), rng.randrange(1754)] = rng.randrange(150, 235)
        page = page.filter(ImageFilter.GaussianBlur(0.6))
    out = io.BytesIO()
    page.save(out, "PDF", resolution=150)
    return out.getvalue()


def _heic(pdf: Path) -> bytes:
    import importlib

    import pypdfium2

    # Not a dependency of the corpus: run with uv run --with pillow-heif.
    importlib.import_module("pillow_heif").register_heif_opener()
    image = pypdfium2.PdfDocument(str(pdf))[0].render(scale=2).to_pil().convert("RGB")
    out = io.BytesIO()
    image.save(out, "HEIF", quality=80)
    return out.getvalue()


def _two_in_one(first: Path, second: Path) -> bytes:
    import pypdfium2

    merged = pypdfium2.PdfDocument.new()
    for path in (first, second):
        source = pypdfium2.PdfDocument(str(path))
        merged.import_pages(source)
    out = io.BytesIO()
    merged.save(out)
    return out.getvalue()


def build(data: Path) -> list[dict[str, Any]]:
    rng = random.Random(SEED)
    gen_root, idp_root, fraud_root, hostile_root = (
        data / "generated",
        data / "idp",
        data / "fraud-run2",
        data / "hostile",
    )
    generated = _load(gen_root / "manifest.json")
    public = _load(idp_root / "manifest.json")
    fraud = _load(fraud_root / "manifest.json")
    hostile = _load(hostile_root / "manifest.json")

    def by_set(name: str) -> list[dict[str, Any]]:
        return [s for s in public if s["set"] == name]

    items: list[dict[str, Any]] = []
    # 70 %: hard genuine documents (350).
    items += [_idp(s, gen_root) for s in generated]  # 80
    items += [_idp(s, idp_root) for s in by_set("arabic-latin-invoices")]  # 91
    items += [_idp(s, idp_root) for s in _pick(rng, by_set("french-invoices"), 50)]
    items += [_idp(s, idp_root) for s in _pick(rng, by_set("payslips"), 50)]
    genuine = [s for s in fraud if s["label"] == "genuine"]
    items += [_fraud(s, fraud_root, "genuine") for s in _pick(rng, genuine, 79)]
    # 15 %: tampered (75): 10 of each generated method, 25 real-world forgeries.
    for method in (
        "cover-incremental",
        "cover-rewritten",
        "cover-scanned",
        "editor-resave",
        "rerendered",
    ):
        forged = [s for s in fraud if s["variant"] == f"fraud/{method}"]
        items += [_fraud(s, fraud_root, "tampered") for s in _pick(rng, forged, 10)]
    real_forged = [s for s in _load(data / "fraud" / "manifest.json") if s["label"] == "fraud"]
    items += [_fraud(s, data / "fraud", "tampered") for s in _pick(rng, real_forged, 25)]
    # 5 %: hostile (25): every file once, alternately through IDP and Fraud, one twice.
    for index, sample in enumerate([*hostile, hostile[5]]):
        common = {
            "category": "hostile",
            "source": str(hostile_root / sample["path"]),
            "filename": sample["name"],
            "expect": sample["expect"],
            "set": "hostile",
            "origin": sample["id"],
        }
        if index % 2:
            items.append(
                {
                    "kind": "fraud",
                    "document_type": "invoice",
                    "locale": "fr",
                    "label": "genuine",
                    **common,
                }
            )
        else:
            items.append({"kind": "idp", "workflow": "invoice", "expected": {}, **common})
    # 10 %: user mistakes (50).
    payslips = [s for s in generated if s["set"] == "generated/fr-payslip"]
    statements = [s for s in generated if s["set"].endswith("statement")]
    for sample in _pick(rng, payslips, 5):  # a payslip sent to the invoice workflow
        items.append(
            _idp(
                sample,
                gen_root,
                "mistake",
                workflow="invoice",
                mistake="wrong-workflow",
                expected={},
            )
        )
    for sample in _pick(rng, statements, 5):  # a statement sent to the payslip workflow
        items.append(
            _idp(
                sample,
                gen_root,
                "mistake",
                workflow="payslip",
                mistake="wrong-workflow",
                expected={},
            )
        )
    for sample in _pick(rng, genuine, 5):  # the same scan sent again with the same Idempotency-Key
        items.append(_fraud(sample, fraud_root, "mistake", mistake="duplicate-same-key"))
    for sample in _pick(
        rng, [s for s in generated if s["variant"] == "digital"], 5
    ):  # the same file twice
        items.append(_idp(sample, gen_root, "mistake", mistake="duplicate-upload"))
    password = next(s for s in hostile if s["name"] == "encrypted-user-password.pdf")
    for _ in range(8):
        items.append(
            {
                "kind": "idp",
                "category": "mistake",
                "mistake": "password-pdf",
                "workflow": "invoice",
                "source": str(hostile_root / password["path"]),
                "filename": "releve-protege.pdf",
                "expected": {},
                "set": "mistake",
                "origin": password["id"],
            }
        )
    photos = [s for s in generated if s["variant"] == "photo"]
    for sample in _pick(rng, photos, 8):
        items.append(_idp(sample, gen_root, "mistake", mistake="heic", heic=True))
    for index in range(7):
        items.append(
            {
                "kind": "idp",
                "category": "mistake",
                "mistake": "blank-scan",
                "workflow": "invoice",
                "blank": index % 2 == 1,
                "expected": {},
                "set": "mistake",
                "origin": f"blank-{index}",
            }
        )
    invoices = [s for s in generated if s["set"].endswith("invoice") and s["variant"] == "digital"]
    for first, second in zip(_pick(rng, invoices, 7), _pick(rng, payslips, 7), strict=True):
        items.append(
            _idp(
                first,
                gen_root,
                "mistake",
                mistake="two-in-one",
                pair=str(gen_root / second["path"]),
            )
        )
    return items


def _content(item: dict[str, Any], index: int) -> tuple[bytes, str]:
    """The file's bytes and suffix; takes the recipe keys out of the item."""
    if item.get("blank") is not None:  # made here, no source file
        return _blank_pdf(item.pop("blank"), index), ".pdf"
    source = Path(item.pop("source"))
    if item.pop("heic", False):
        return _heic(source), ".heic"
    if "pair" in item:
        return _two_in_one(source, Path(item.pop("pair"))), ".pdf"
    return source.read_bytes(), (source.suffix if source.suffix != ".bin" else "")


def write(data: Path, items: list[dict[str, Any]]) -> Path:
    rng = random.Random(SEED + 1)
    rng.shuffle(items)
    out = data / "replay"
    shutil.rmtree(out, ignore_errors=True)
    (out / "files").mkdir(parents=True)
    step = SECONDS / len(items)
    samples = []
    for index, item in enumerate(items):
        blob, suffix = _content(item, index)
        sample_id = f"r{index:03d}"
        path = f"files/{sample_id}{suffix or '.bin'}"
        (out / path).write_bytes(blob)
        filename = item.pop("filename", None) or f"{item['origin']}{suffix}"
        samples.append(
            {
                "id": sample_id,
                "path": path,
                "filename": filename,
                "account": "abc"[index % 3],
                "at": round(index * step, 1),
                **item,
            }
        )
    (out / "manifest.json").write_text(
        json.dumps(
            {"seed": SEED, "seconds": SECONDS, "samples": samples}, ensure_ascii=False, indent=1
        ),
        encoding="utf-8",
    )
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("data", type=Path, help="benchmarks/corpus/.data")
    args = parser.parse_args()
    items = build(args.data)
    out = write(args.data, items)
    counts: dict[str, int] = {}
    for item in items:
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    print(f"{len(items)} uploads in {out}: {counts}")


if __name__ == "__main__":
    main()
