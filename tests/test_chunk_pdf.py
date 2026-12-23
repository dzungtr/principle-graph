from __future__ import annotations

from principle_graph.extraction_contract import chunk_pdf


def _pdf(pages: list[list[str]]) -> bytes:
    """A minimal PDF with one Helvetica text line per string."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, lines in enumerate(pages):
        stream = "BT /F1 12 Tf 14 TL 72 720 Td " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
        objects.append("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                       f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{offset:010d} 00000 n \n" for offset in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return bytes(out)


def test_chunk_pdf_reads_each_page_with_plain_newlines(tmp_path):
    path = tmp_path / "two.pdf"
    path.write_bytes(_pdf([["Rates rose in May.", "Demand then fell."], ["Supply recovered."]]))

    chunks = chunk_pdf(str(path), "two.pdf")

    assert [(chunk.text, chunk.pages) for chunk in chunks] == [
        ("Rates rose in May.\nDemand then fell.", (1,)),
        ("Supply recovered.", (2,)),
    ]


def test_line_end_hyphen_is_kept_as_a_hyphen(tmp_path):
    path = tmp_path / "hyphen.pdf"
    path.write_bytes(_pdf([["the first-past-", "the-post system"]]))

    (chunk,) = chunk_pdf(str(path), "hyphen.pdf")

    assert chunk.text == "the first-past-\nthe-post system"
