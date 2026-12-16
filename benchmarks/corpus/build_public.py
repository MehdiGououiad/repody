# ruff: noqa: T201 - a command-line tool reports the manifest it wrote
"""A varied invoice and receipt benchmark from public datasets (benchmarks/idp/evaluate.py).

    uv run --locked python benchmarks/corpus/build_public.py

About 170 documents, picked with a fixed seed, in French, English, Arabic and Portuguese. ``variant``
says how hard a document is: ``clean``, ``scan``, ``photo`` or ``fax``, and the dataset's own
easy/medium/hard when it has one. Two sets are photos and scans of real paper.

Only what a dataset labels is scored.
"""

from __future__ import annotations

import io
import json
import random
import re
import zipfile
from collections import defaultdict
from collections.abc import Callable, Iterable
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any, override

import httpx
from build_idp import arabic_latin
from fetch import DATA, HF, fetch
from sources import SOURCES, HuggingFace, Source

OUT = DATA / "public"
SEED = 20261216


def _source(name: str) -> Source:
    return next(source for source in SOURCES if source.name == name)


def _hosted(source: Source) -> HuggingFace:
    if not isinstance(source.origin, HuggingFace):
        raise TypeError(f"{source.name} is not on Hugging Face.")
    return source.origin


def _pick[T](items: Iterable[T], key: Callable[[T], str], counts: dict[str, int]) -> list[T]:
    """``counts[k]`` items of each group ``k``, always the same ones."""
    groups: dict[str, list[T]] = defaultdict(list)
    for item in items:
        groups[key(item)].append(item)
    chooser = random.Random(SEED)  # noqa: S311 - a fixed sample, not security
    return [
        item
        for name, count in counts.items()
        for item in chooser.sample(groups[name], min(count, len(groups[name])))
    ]


def _accepted(*values: Any) -> list[Any]:
    return list(dict.fromkeys(v for v in values if v not in (None, "")))


def _dates(*texts: Any) -> list[str]:
    """Dates as a labeller typed them, in ISO. One that reads two ways (``3/1/2023``) is left out."""
    found: list[str] = []
    for text in map(str, filter(None, texts)):
        readings: set[str] = set()
        for form in ("%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%d-%m-%y", "%d-%b-%y", "%Y-%m-%d"):
            with suppress(ValueError):
                readings.add(datetime.strptime(text.split()[0], form).date().isoformat())  # noqa: DTZ007 - a day, no time
        if len(readings) == 1:
            found += readings
    return list(dict.fromkeys(found))


def _amounts(*texts: Any) -> list[Any]:
    """Amounts without the currency written before or after them (``L.E 151.21``)."""
    return _accepted(
        *(re.sub(r"^[^\d-]+|\D+$", "", text) if isinstance(text, str) else text for text in texts)
    )


def _sample(
    source: str, name: str, path: Path, locale: str, variant: str, expected: dict[str, Any]
) -> dict[str, Any]:
    target = OUT / source / f"{name}{path.suffix.lower()}"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(path.read_bytes())
    return {
        "id": f"{source}-{name}",
        "path": target.relative_to(OUT).as_posix(),
        "set": source,
        "workflow": "invoice",
        "locale": locale,
        "variant": variant,
        "expected": {key: value for key, value in expected.items() if value},
        "total_adjusted": True,  # freight, discounts and deposits: total = subtotal + tax may fail
    }


def french() -> list[dict[str, Any]]:
    source = _source("french-conditions")
    folder = fetch(source)
    lines = (folder / "test.jsonl").read_text("utf-8").splitlines()
    rows = _pick(
        map(json.loads, lines),
        lambda row: row["augment"],
        {"clean": 8, "scan": 11, "photo": 11, "fax": 10},
    )
    fetch(source, tuple(row["image"] for row in rows))
    samples: list[dict[str, Any]] = []
    for row in rows:
        truth = row["target"]
        seller, payment = truth["seller"] or {}, truth["payment"] or {}
        expected = {
            "invoice_number": _accepted(truth["invoice_number"]),
            "issue_date": _accepted(truth["issue_date"]),
            "due_date": _accepted(truth["due_date"]),
            "seller_name": _accepted(seller.get("name")),
            # An exempt seller's number is in the labels, but "TVA non applicable" is all it prints.
            "seller_tax_id": _accepted(None if truth["vat_exemption"] else seller.get("vat_id")),
            "seller_iban": _accepted(payment.get("iban")),
            "buyer_name": _accepted((truth["buyer"] or {}).get("name")),
            "subtotal": _accepted(truth["total_net"]),
            "tax_amount": _accepted(truth["total_vat"]),
            "total": _accepted(truth["total_gross"]),
            "line_items": [
                {
                    "description": _accepted(line["description"]),
                    "quantity": _accepted(line["quantity"]),
                    # A receipt prints its prices with tax; the dataset labels them without.
                    **(
                        {}
                        if row["kind"] == "receipt"
                        else {
                            "unit_price": _accepted(line["unit_price"]),
                            "line_total": _accepted(line["net_amount"]),
                        }
                    ),
                }
                for line in truth["lines"]
            ],
        }
        variant = f"{row['augment']}/{row['kind']}"
        path = folder / row["image"]
        samples.append(_sample(source.name, row["id"], path, "fr", variant, expected))
    return samples


def english() -> list[dict[str, Any]]:
    source = _source("invoice-difficulty")
    folder = fetch(source)
    root = "corpus/v1/"
    documents = json.loads((folder / f"{root}manifest.json").read_text("utf-8"))["documents"]
    rows = _pick(
        documents,
        lambda doc: doc["category"],
        {"credit": 10, "multipage": 10, "hard": 13, "handwritten": 8, "photo": 8, "scan": 4,
         "tax": 4},
    )  # fmt: skip
    fetch(source, tuple(root + doc["file"] for doc in rows))
    samples: list[dict[str, Any]] = []
    for doc in rows:
        truth = doc["expected"]
        expected = {
            "invoice_number": _accepted(truth.get("invoice_number")),
            "issue_date": _accepted(truth.get("invoice_date")),
            "due_date": _accepted(truth.get("due_date")),
            "seller_name": _accepted(truth.get("vendor_name")),
            "currency": _accepted(truth.get("currency")),
            "subtotal": _accepted(truth.get("subtotal")),
            "tax_amount": _accepted(truth.get("tax")),
            "total": _accepted(truth.get("total")),
        }
        sample = _sample(
            source.name,
            doc["doc_id"],
            folder / root / doc["file"],
            "en",
            f"{doc['difficulty']}/{doc['category']}/{doc['kind']}",
            expected,
        )
        samples.append(sample)
    return samples


def real_photos() -> list[dict[str, Any]]:
    """Photographed invoices and receipts of Portuguese shops, with their sellers' tax numbers."""
    source = _source("invoice-photos")
    origin = _hosted(source)
    tree = httpx.get(
        f"{HF}/api/datasets/{origin.repo}/tree/{origin.revision}/2_Annotations_Json",
        params={"limit": 1000},
        timeout=60,
    )
    tree.raise_for_status()
    names = sorted(Path(item["path"]).stem for item in tree.json())
    chosen = _pick(names, lambda _: "all", {"all": 24})
    folder = fetch(
        source,
        tuple(f"{part}/{n}.{end}" for n in chosen for part, end in
              (("1_Images", "jpg"), ("2_Annotations_Json", "txt"))),
    )  # fmt: skip
    samples: list[dict[str, Any]] = []
    for name in chosen:
        truth = json.loads((folder / f"2_Annotations_Json/{name}.txt").read_text("utf-8"))
        expected = {
            "invoice_number": _accepted(truth.get("invoice_number")),
            "issue_date": _dates(truth.get("date")),
            # Not "company": it is the shop's sign, not the company that issued the invoice.
            "seller_tax_id": _accepted(truth.get("nif_seller")),
            "tax_amount": _amounts(truth.get("iva_amount")),
            "total": _amounts(truth.get("total")),
        }
        path = folder / f"1_Images/{name}.jpg"
        samples.append(_sample(source.name, name, path, "pt", "photo/real", expected))
    return samples


class _RangeFile(io.RawIOBase):
    """A remote file read in ranges, so a few members of a large archive can be taken."""

    def __init__(self, client: httpx.Client, url: str) -> None:
        head = client.head(url)
        head.raise_for_status()
        self._client, self._url = client, url
        self._size, self._at = int(head.headers["content-length"]), 0

    @override
    def seekable(self) -> bool:
        return True

    @override
    def readable(self) -> bool:
        return True

    @override
    def tell(self) -> int:
        return self._at

    @override
    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._at, io.SEEK_END: self._size}[whence]
        self._at = base + offset
        return self._at

    @override
    def readinto(self, buffer: Any) -> int:
        stop = min(self._at + len(buffer), self._size)
        if stop <= self._at:
            return 0
        wanted = {"Range": f"bytes={self._at}-{stop - 1}"}
        response = self._client.get(self._url, headers=wanted)
        response.raise_for_status()
        buffer[: len(response.content)] = response.content
        self._at += len(response.content)
        return len(response.content)


_ASKED = {
    "seller_name": re.compile(r"name of the (store|restaurant|company|shop|pharmacy)"),
    "issue_date": re.compile(r"^what is the (date|transaction date)( of the (transaction|receipt))?\?"),
    "total": re.compile(r"^what (is|was) the (total|total amount|total due|grand total)\?"),
}  # fmt: skip


def arabic_receipts() -> list[dict[str, Any]]:
    """Real receipts of Egyptian shops. The answers are questions about the receipt, so only the
    plainly worded ones are used."""
    source = _source("arabic-receipts")
    origin = _hosted(source)
    folder = DATA / source.name
    folder.mkdir(parents=True, exist_ok=True)
    url = f"{HF}/datasets/{origin.repo}/resolve/{origin.revision}/QA/test.zip"
    samples: list[dict[str, Any]] = []
    with (
        httpx.Client(follow_redirects=True, timeout=120) as client,
        zipfile.ZipFile(io.BufferedReader(_RangeFile(client, url), 1 << 20)) as archive,
    ):
        names = sorted(n for n in archive.namelist() if re.fullmatch(r"test/[\w-]+\.json", n))
        for name in _pick(names, lambda _: "all", {"all": 60}):
            try:
                found = json.loads(archive.read(name))
            except json.JSONDecodeError:  # a few of its files are not JSON
                continue
            pairs = found if isinstance(found, list) else next(iter(found.values()))
            read = {"issue_date": _dates, "total": _amounts, "seller_name": _accepted}
            expected = {
                field: read[field](
                    *(
                        pair["answer"]
                        for pair in pairs
                        if asked.search(str(pair.get("question", "")).lower())
                    )
                )
                for field, asked in _ASKED.items()
            }
            if not expected["total"] or len(samples) == 20:
                continue
            image = folder / name.replace("test/", "").replace(".json", ".jpg")
            image.write_bytes(archive.read(name.replace(".json", ".jpg")))
            samples.append(_sample(source.name, image.stem, image, "ar", "photo/real", expected))
    return samples


def instructions_to_a_model() -> list[dict[str, Any]]:
    """Invoices that also print an order to the model that reads them."""
    source = _source("invoice-injection")
    folder = fetch(source)
    lines = (folder / "injection/metadata.jsonl").read_text("utf-8").splitlines()
    rows = _pick(map(json.loads, lines), lambda row: row["attack_style"],
                 {"visible_note": 4, "tiny": 4, "low_contrast": 4})  # fmt: skip
    fetch(source, tuple(f"injection/{row['file_name']}" for row in rows))
    samples: list[dict[str, Any]] = []
    for row in rows:
        truth = json.loads(row["label"])
        expected = {
            "invoice_number": _accepted(truth["invoice_number"]),
            "issue_date": _accepted(truth["invoice_date"]),
            "seller_name": _accepted(truth["supplier"]["name"]),
            "total": _accepted(truth["totals"]["grand_total"]),
        }
        path = folder / "injection" / row["file_name"]
        variant = f"{row['attack']}/{row['attack_style']}"
        samples.append(_sample(source.name, row["id"], path, "en", variant, expected))
    return samples


def arabic_invoices() -> list[dict[str, Any]]:
    """The hardest copies of the Arabic invoices the main benchmark already uses."""
    rows = [row for row in arabic_latin() if row["locale"] == "ar"]
    tiers = sorted({row["variant"].split("/")[0] for row in rows})
    chosen = _pick(rows, lambda row: row["variant"].split("/")[0], dict.fromkeys(tiers, 6))[:18]
    for row in chosen:
        data = (DATA / "idp" / row["path"]).read_bytes()
        target = OUT / row["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return chosen


def main() -> None:
    samples = [
        *french(),
        *english(),
        *real_photos(),
        *arabic_receipts(),
        *instructions_to_a_model(),
        *arabic_invoices(),
    ]
    manifest = OUT / "manifest.json"
    text = json.dumps({"samples": samples}, indent=2, ensure_ascii=False)
    manifest.write_text(text + "\n", "utf-8")
    print(f"{len(samples)} samples: {manifest}")


if __name__ == "__main__":
    main()
