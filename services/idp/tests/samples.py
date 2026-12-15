"""PDFs with visible text, hidden text and full-page images, for the tests."""

import io
import zlib

VISIBLE, HIDDEN = 0, 3  # PDF text render modes
MIXED = -1  # visible lines, then one hidden


def pdf(*pages: tuple[int | None, bool]) -> bytes:
    """A PDF with one page per (text render mode or None, covered by a full-page image)."""
    count = len(pages)
    kids = " ".join(f"{4 + 2 * index} 0 R" for index in range(count))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {count} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    image = 4 + 2 * count
    for index, (mode, scanned) in enumerate(pages):
        content = "q 595 0 0 842 0 0 cm /Im Do Q\n" if scanned else ""
        if mode is not None:
            lines = "".join(f"(Ligne {n} Prestation 1 418,90 EUR) Tj T*\n" for n in range(30))
            hidden = f"{HIDDEN} Tr (Total 9 999,99 EUR) Tj\n" if mode == MIXED else ""
            content += f"BT /F 12 Tf 20 TL {max(mode, 0)} Tr 50 800 Td\n{lines}{hidden}ET"
        objects += [
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {5 + 2 * index} 0 R"
                f" /Resources << /Font << /F 3 0 R >> /XObject << /Im {image} 0 R >> >> >>"
            ).encode(),
            f"<< /Length {len(content)} >>\nstream\n{content}\nendstream".encode(),
        ]
    pixels = zlib.compress(b"\x80" * (1240 * 1754))  # A4 at 150 DPI
    objects.append(
        b"<< /Type /XObject /Subtype /Image /Width 1240 /Height 1754 /ColorSpace /DeviceGray"
        b" /BitsPerComponent 8 /Filter /FlateDecode /Length %d >>\nstream\n%b\nendstream"
        % (len(pixels), pixels)
    )
    out = io.BytesIO(b"%PDF-1.7\n")
    out.seek(0, io.SEEK_END)
    offsets: list[int] = []
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n%b\nendobj\n" % (number, body))
    xref = out.tell()
    size = len(objects) + 1
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % size)
    out.writelines(b"%010d 00000 n \n" % offset for offset in offsets)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (size, xref))
    return out.getvalue()
