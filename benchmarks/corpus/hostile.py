# ruff: noqa: T201 - a CLI tool reports what it wrote
"""Make hostile and malformed uploads for the abuse tests (docs/testing/end-to-end.md, section 5).

    uv run --locked python benchmarks/corpus/hostile.py benchmarks/corpus/.data/hostile

Each file is what a careless or hostile client sends. `expect` says what a sound platform does:
`reject` (a 4xx at upload, never a 5xx), `fail` (accepted, then a clean failed run with a reason),
or `process` (a normal result). benchmarks/staging/hostile.py sends them to staging.
"""

from __future__ import annotations

import argparse
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pikepdf
from PIL import Image


def _pdf(
    pages: int = 1,
    text: str = "Facture 2026-001 Total 1 234,56 EUR",
    size: tuple[float, float] = (595, 842),
) -> bytes:
    with pikepdf.Pdf.new() as pdf:
        for _ in range(pages):
            page = pdf.add_blank_page(page_size=size)
            page.Resources = pikepdf.Dictionary(
                Font=pikepdf.Dictionary(
                    F1=pikepdf.Dictionary(
                        Type=pikepdf.Name.Font,
                        Subtype=pikepdf.Name.Type1,
                        BaseFont=pikepdf.Name.Helvetica,
                    )
                )
            )
            page.Contents = pdf.make_stream(
                f"BT /F1 14 Tf 72 760 Td ({text}) Tj ET".encode("latin-1")
            )
        out = io.BytesIO()
        pdf.save(out, deterministic_id=True)
        return out.getvalue()


def _encrypted(user: str) -> bytes:
    with pikepdf.open(io.BytesIO(_pdf())) as pdf:
        out = io.BytesIO()
        pdf.save(out, encryption=pikepdf.Encryption(owner="owner-secret", user=user, R=6))
        return out.getvalue()


def _javascript() -> bytes:
    with pikepdf.open(io.BytesIO(_pdf())) as pdf:
        pdf.Root.OpenAction = pikepdf.Dictionary(
            S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert('x');")
        )
        out = io.BytesIO()
        pdf.save(out)
        return out.getvalue()


def _deep_nesting(depth: int = 50_000) -> bytes:
    body = b"[" * depth + b"]" * depth
    return (
        b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R /Junk " + body + b" >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\n"
        b"trailer\n<< /Root 1 0 R >>\n%%EOF\n"
    )


def _xref_loop() -> bytes:
    """A trailer whose /Prev points at its own xref section."""
    head = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\n"
    xref_at = len(head)
    xref = (
        b"xref\n0 3\n0000000000 65535 f \n"
        + f"{9:010d} 00000 n \n".encode()
        + f"{head.index(b'2 0 obj'):010d} 00000 n \n".encode()
    )
    trailer = f"trailer\n<< /Size 3 /Root 1 0 R /Prev {xref_at} >>\nstartxref\n{xref_at}\n%%EOF\n".encode()
    return head + xref + trailer


def _png(width: int, height: int, mode: str = "1") -> bytes:
    out = io.BytesIO()
    Image.new(mode, (width, height), 1).save(out, "PNG", optimize=True)
    return out.getvalue()


def _polyglot() -> bytes:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("payload.txt", "hidden payload")
    return _pdf() + archive.getvalue()


def files() -> list[dict[str, Any]]:
    small = _pdf()
    return [
        {"name": "empty.pdf", "data": b"", "expect": "reject"},
        {"name": "windows-exe.pdf", "data": b"MZ\x90\x00" + b"\x00" * 2048, "expect": "reject"},
        {
            "name": "html-page.pdf",
            "data": b"<html><script>alert(1)</script></html>",
            "expect": "reject",
        },
        {
            "name": "script.svg",
            "data": b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            "expect": "reject",
        },
        {"name": "zip-archive.pdf", "data": _polyglot()[len(small) :], "expect": "reject"},
        # Real exports sometimes carry bytes before the header; PDF readers accept up to 1 KB.
        {"name": "preamble.pdf", "data": b"\r\n" + small, "expect": "process"},
        {"name": "truncated.pdf", "data": small[: len(small) // 2], "expect": "fail"},
        {"name": "encrypted-user-password.pdf", "data": _encrypted("1234"), "expect": "fail"},
        {"name": "encrypted-owner-only.pdf", "data": _encrypted(""), "expect": "process"},
        {"name": "javascript-openaction.pdf", "data": _javascript(), "expect": "process"},
        {"name": "pages-250.pdf", "data": _pdf(pages=250), "expect": "fail"},
        {"name": "page-200in-square.pdf", "data": _pdf(size=(14400, 14400)), "expect": "process"},
        {"name": "deep-nesting.pdf", "data": _deep_nesting(), "expect": "fail"},
        {"name": "xref-loop.pdf", "data": _xref_loop(), "expect": "fail"},
        {"name": "pdf-zip-polyglot.pdf", "data": _polyglot(), "expect": "process"},
        {"name": "bomb-60000px.png", "data": _png(60_000, 60_000), "expect": "fail"},
        {"name": "one-pixel.png", "data": _png(1, 1, "RGB"), "expect": "process"},
        {
            "name": "jpeg-header-only.jpg",
            "data": b"\xff\xd8\xff\xe0" + b"\x00" * 64,
            "expect": "fail",
        },
        {
            "name": "oversize-26mb.pdf",
            "data": small + b"%" + b"0" * (26 * 1024 * 1024),
            "expect": "reject",
        },
        # Hostile names on a valid file: stored and shown, never used as a path or a formula.
        {"name": "../../../etc/passwd.pdf", "data": small, "expect": "process"},
        {
            "name": '=HYPERLINK("http://attacker.example/x","invoice").pdf',
            "data": small,
            "expect": "process",
        },
        {"name": "invoice‮fdp.exe", "data": small, "expect": "process"},
        {"name": "x" * 300 + ".pdf", "data": small, "expect": "process"},
        {"name": "<img src=x onerror=alert(1)>.pdf", "data": small, "expect": "process"},
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description="Make hostile uploads.")
    parser.add_argument("dir", type=Path)
    args = parser.parse_args()
    (args.dir / "files").mkdir(parents=True, exist_ok=True)
    manifest = []
    for index, item in enumerate(files()):
        stored = f"files/{index:02d}.bin"
        (args.dir / stored).write_bytes(item["data"])
        manifest.append(
            {
                "id": f"hostile-{index:02d}",
                "name": item["name"],
                "path": stored,
                "expect": item["expect"],
            }
        )
    (args.dir / "manifest.json").write_text(
        json.dumps({"samples": manifest}, ensure_ascii=False, indent=1), "utf-8"
    )
    print(f"{len(manifest)} files: {args.dir}")


if __name__ == "__main__":
    main()
