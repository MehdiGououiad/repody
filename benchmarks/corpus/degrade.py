# ruff: noqa: T201 - a CLI tool reports what it wrote
"""Make scanned and photographed copies of the generated PDFs and write their IDP manifest.

    uv run --locked python benchmarks/corpus/degrade.py benchmarks/corpus/.data/generated

Every generated document is kept as a digital PDF and gets one image-only copy per form below,
so the same ground truth is read three ways (docs/testing/end-to-end.md, section 1b):

- `scan`: 200 dpi greyscale, a small rotation, sensor noise, JPEG quality 55.
- `photo`: 150 dpi, a skew, uneven lighting from one side, softer focus, JPEG quality 45.
- `fax`: 150 dpi, one bit per pixel.

The copies carry no text layer, as a real scan would before OCR. Writes `<dir>/manifest.json`.
"""

from __future__ import annotations

import argparse
import io
import json
import random
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
from PIL import Image, ImageChops, ImageDraw, ImageFilter


def _pages(pdf: Path, dpi: int) -> list[Image.Image]:
    doc = pdfium.PdfDocument(pdf)
    try:
        scale: Any = dpi / 72  # pypdfium2 takes a float scale; its annotation says int
        return [page.render(scale=scale).to_pil().convert("L") for page in doc]
    finally:
        doc.close()


def _noise(image: Image.Image, rng: random.Random, amount: int) -> Image.Image:
    noise = Image.effect_noise(image.size, amount)
    return ImageChops.blend(image, noise, 0.08 + rng.random() * 0.04)


def scan(image: Image.Image, rng: random.Random) -> Image.Image:
    image = image.rotate(rng.uniform(-1.5, 1.5), resample=Image.Resampling.BICUBIC, fillcolor=255)
    return _noise(image, rng, 40)


def photo(image: Image.Image, rng: random.Random) -> Image.Image:
    w, h = image.size
    shear = rng.uniform(-0.04, 0.04)
    image = image.transform(
        (w, h), Image.Transform.AFFINE, (1, shear, -shear * h / 2, 0, 1, 0), fillcolor=200
    )
    shade = Image.linear_gradient("L").resize((w, h)).rotate(rng.choice([0, 90, 180, 270]))
    shade = shade.point([round(255 - v * 0.35) for v in range(256)])
    image = ImageChops.multiply(image, shade)
    image = image.filter(ImageFilter.GaussianBlur(rng.uniform(0.6, 1.1)))
    return _noise(image, rng, 60)


def fax(image: Image.Image, rng: random.Random) -> Image.Image:
    image = image.rotate(rng.uniform(-0.8, 0.8), resample=Image.Resampling.BICUBIC, fillcolor=255)
    image = _noise(image, rng, 30)
    bw = image.point([255 if v > 150 else 0 for v in range(256)]).convert("1")
    ImageDraw.Draw(bw).line((0, 8, bw.width, 8), fill=0, width=2)  # the fax header rule
    return bw.convert("L")


FORMS = {"scan": (200, scan, 55), "photo": (150, photo, 45), "fax": (150, fax, 70)}


def _save(images: list[Image.Image], dpi: int, quality: int, out: Path) -> None:
    jpegs = []
    for image in images:
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=quality)
        jpegs.append(Image.open(io.BytesIO(buffer.getvalue())))
    jpegs[0].save(out, "PDF", save_all=True, append_images=jpegs[1:], resolution=dpi)


def main() -> None:
    parser = argparse.ArgumentParser(description="Make scanned copies and the manifest.")
    parser.add_argument("dir", type=Path)
    parser.add_argument("--seed", type=int, default=20261209)
    args = parser.parse_args()
    rng = random.Random(args.seed)  # noqa: S311 - reproducible test data, not security
    samples: list[dict[str, Any]] = []
    for truth_file in sorted((args.dir / "truth").glob("*.json")):
        truth = json.loads(truth_file.read_text("utf-8"))
        pdf = args.dir / "pdf" / f"{truth['id']}.pdf"
        base = {k: truth[k] for k in ("set", "workflow", "locale", "expected")}
        samples.append({**base, "id": truth["id"], "path": f"pdf/{pdf.name}", "variant": "digital"})
        for form, (dpi, degrade, quality) in FORMS.items():
            (args.dir / form).mkdir(exist_ok=True)
            out = args.dir / form / pdf.name
            _save([degrade(page, rng) for page in _pages(pdf, dpi)], dpi, quality, out)
            samples.append(
                {
                    **base,
                    "id": f"{truth['id']}-{form}",
                    "path": f"{form}/{pdf.name}",
                    "variant": form,
                }
            )
    manifest = args.dir / "manifest.json"
    manifest.write_text(json.dumps({"samples": samples}, ensure_ascii=False, indent=1), "utf-8")
    print(f"{len(samples)} samples: {manifest}")


if __name__ == "__main__":
    main()
