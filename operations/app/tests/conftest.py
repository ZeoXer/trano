from pathlib import Path
from zipfile import ZipFile

import pytest


@pytest.fixture
def linked_pptx(tmp_path: Path) -> Path:
    """Real OOXML runs exercise AnyDoc's LinkTarget and nested link content."""
    path = tmp_path / "links.pptx"
    external_runs = "".join(
        '<a:r><a:rPr><a:hlinkClick r:id="rId4"/></a:rPr>'
        f'<a:t>{text}</a:t></a:r>'
        for text in ("Open ", "KPI ", "report ", "data ", "now")
    )
    paragraphs = (
        '<a:p>' + external_runs + '</a:p>'
        '<a:p><a:r><a:rPr b="1"><a:hlinkClick r:id="rId4"/></a:rPr>'
        '<a:t>KPI</a:t></a:r><a:r><a:rPr><a:hlinkClick r:id="rId4"/></a:rPr>'
        '<a:t> report</a:t></a:r></a:p>'
        '<a:p><a:r><a:rPr><a:hlinkClick r:id="rId5" action="ppaction://hlinksldjump"/>'
        '</a:rPr><a:t>slide 1</a:t></a:r></a:p>'
    )
    relationships = (
        '<Relationship Id="rId4" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
        'Target="https://example.com/kpi" TargetMode="External"/>'
        '<Relationship Id="rId5" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
        'Target="slide1.xml"/>'
    )
    with ZipFile(Path(__file__).with_name("fixtures") / "rich.pptx") as source, ZipFile(path, "w") as target:
        for entry in source.infolist():
            data = source.read(entry.filename)
            if entry.filename == "ppt/slides/slide1.xml":
                data = data.decode().replace(
                    '<a:p><a:r><a:t>L1</a:t></a:r></a:p>', paragraphs
                ).encode()
            elif entry.filename == "ppt/slides/_rels/slide1.xml.rels":
                data = data.decode().replace('</Relationships>', relationships + '</Relationships>').encode()
            target.writestr(entry, data)
    return path


def _minimal_text_pdf(text: str) -> bytes:
    safe_text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 18 Tf 72 720 Td ({safe_text}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode("ascii"))
        output.extend(body)
        output.extend(b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(output)


@pytest.fixture
def text_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "searchable.pdf"
    path.write_bytes(_minimal_text_pdf("Operation PDF source text"))
    return path
