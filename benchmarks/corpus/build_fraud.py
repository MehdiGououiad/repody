# ruff: noqa: T201 - a command-line tool reports the manifest it wrote
"""Turn the fetched Fraud datasets into a Fraud benchmark manifest (benchmarks/fraud/evaluate.py).

    uv run --locked python benchmarks/corpus/build_fraud.py

PDF-edit-forgery-100: each pair (genuine original and its edited copy) is one group, so a pair never
straddles partitions. Every file is in the `holdout` partition: nothing is tuned on it. The edited
copies carry no expected codes, because the dataset says what was changed, not how; a copy counts as
caught when it goes to review. Writes `.data/fraud/manifest.json` next to the extracted files.
"""

from __future__ import annotations

import json
import re
import zipfile

from fetch import DATA, fetch
from sources import SOURCES

OUT = DATA / "fraud"
_PAIR = re.compile(r"^(?P<label>genuine|forged)/(?P<id>P\d{3})_(?P<kind>[a-z-]+?)_")
_DOCUMENT_TYPES = {"bank-statement": "bank_statement", "invoice-or-payment": "invoice"}


def _edit_notes(text: str) -> dict[str, dict[str, str]]:
    """The `Edited page`, `Field`, `Before` and `After` lines of each pair in EDIT_LOCATIONS.txt."""
    notes: dict[str, dict[str, str]] = {}
    for block in re.split(r"\n(?=P\d{3} \| )", text):
        if match := re.match(r"(P\d{3}) \| ", block):
            fields = dict(re.findall(r"^(Edited page|Field|Before|After): (.*)$", block, re.M))
            notes[match.group(1)] = fields
    return notes


def pdf_edit_forgery_100() -> list[dict[str, object]]:
    source = next(s for s in SOURCES if s.name == "pdf-edit-forgery-100")
    archive = fetch(source) / "PDF-edit-forgery-100.zip"
    target = OUT / "pdf-edit-forgery-100"
    samples: list[dict[str, object]] = []
    with zipfile.ZipFile(archive) as zipped:
        notes = _edit_notes(zipped.read("EDIT_LOCATIONS.txt").decode("utf-8"))
        for name in sorted(zipped.namelist()):
            match = _PAIR.match(name)
            if not match or not name.endswith(".pdf"):
                continue
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(zipped.read(name))
            pair, kind = match.group("id"), match.group("kind")
            forged = match.group("label") == "forged"
            samples.append(
                {
                    "id": f"pef-{pair}-{'forged' if forged else 'genuine'}",
                    "path": path.relative_to(OUT).as_posix(),
                    "label": "fraud" if forged else "genuine",
                    "group": f"pef-{pair}",
                    "document_type": next(
                        (v for k, v in _DOCUMENT_TYPES.items() if kind.startswith(k)), "generic"
                    ),
                    "locale": "en",
                    "variant": f"pdf-edit-forgery-100/{kind}",
                    "partition": "holdout",
                    "expected_codes": [],
                    "edit": notes.get(pair, {}) if forged else {},
                }
            )
    return samples


def main() -> None:
    samples = pdf_edit_forgery_100()
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = OUT / "manifest.json"
    manifest.write_text(json.dumps({"samples": samples}, indent=2) + "\n", "utf-8")
    print(f"{len(samples)} samples: {manifest}")


if __name__ == "__main__":
    main()
