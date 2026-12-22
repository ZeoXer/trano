from pathlib import Path

import pytest

from doc2md.converter import PdfTextExtractionError
from doc2md.models import Source, SourceFile
from doc2md.pipeline import prepare_inputs


FIXTURES = Path(__file__).with_name("fixtures")


def _file(path: Path, *, id: str = "F1", mimetype: str = "application/octet-stream") -> SourceFile:
    return SourceFile(id=id, name=path.name, mimetype=mimetype, size=path.stat().st_size, local_path=path)


def _prepare(source: Source, tmp_path: Path):
    return prepare_inputs(
        source, tmp_path / "generated", asset_git_root="assets", asset_link_root="assets"
    )


def test_office_pipeline_extracts_assets_with_git_and_markdown_paths(tmp_path):
    deck = FIXTURES / "rich.pptx"
    result = _prepare(Source(kind="file", files=[_file(deck)]), tmp_path)

    assert len(result.generated_assets) == 1
    assert result.generated_assets[0].git_path == "assets/F1/0.png"
    assert "assets/F1/0.png" in result.extracted_markdown
    assert deck not in [item.local_path for item in result.generated_assets]


@pytest.mark.parametrize(
    "kind, heading",
    [("chat", "## 對話紀錄"), ("slack", "## Slack 討論"), ("web", "## 網頁內容"), ("note", "## 筆記草稿")],
)
def test_text_is_labelled_by_source_kind_before_attachments(tmp_path, monkeypatch, kind, heading):
    monkeypatch.setattr(
        "doc2md.pipeline.convert",
        lambda path, **kwargs: {"markdown": Path(path).read_text(encoding="utf-8"), "warnings": [], "assets": []},
    )
    attachment = tmp_path / "notes.csv"
    attachment.write_text("message\nattachment body\n", encoding="utf-8")
    source = Source(kind=kind, text="first\n\nsecond", files=[_file(attachment, mimetype="text/csv")])

    result = _prepare(source, tmp_path)

    assert result.extracted_markdown.startswith(f"{heading}\n\nfirst\n\nsecond")
    assert "## Attachment: notes.csv" in result.extracted_markdown
    assert "attachment body" in result.extracted_markdown
    assert result.extracted_markdown.index("second") < result.extracted_markdown.index("Attachment")


def test_text_only_source_needs_no_converter(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("converter must not run without attachments")

    monkeypatch.setattr("doc2md.pipeline.convert", fail)
    result = _prepare(Source(kind="chat", text="只有文字"), tmp_path)

    assert result.extracted_markdown == "## 對話紀錄\n\n只有文字"
    assert result.model_files == []


def test_empty_source_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="沒有文字或附件"):
        _prepare(Source(kind="chat", text="  "), tmp_path)


def test_pdf_pipeline_extracts_text_and_keeps_original_for_multimodal_agent(text_pdf, tmp_path):
    result = _prepare(Source(kind="file", files=[_file(text_pdf, mimetype="application/pdf")]), tmp_path)

    assert "Operation PDF source text" in result.extracted_markdown
    assert result.model_files == [text_pdf]
    assert result.generated_assets == []
    assert result.warnings == []


def test_pdf_pipeline_falls_back_to_agent_when_text_extraction_fails(monkeypatch, tmp_path):
    pdf = tmp_path / "scanned.pdf"
    pdf.write_bytes(b"%PDF-scanned")

    def fail_conversion(*args, **kwargs):
        raise PdfTextExtractionError("image-only PDF")

    monkeypatch.setattr("doc2md.pipeline.convert", fail_conversion)
    result = _prepare(Source(kind="file", files=[_file(pdf, mimetype="application/pdf")]), tmp_path)

    assert "無法抽取文字" in result.extracted_markdown
    assert result.model_files == [pdf]
    assert "多模態 Agent" in result.warnings[0]


def _png_bytes(width: int, height: int) -> bytes:
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (width, height), "red").save(buffer, "PNG")
    return buffer.getvalue()


def test_image_attachment_is_published_as_asset_and_sent_to_the_model(tmp_path):
    shot = tmp_path / "shot.png"
    shot.write_bytes(_png_bytes(40, 30))

    result = _prepare(Source(kind="chat", files=[_file(shot, id="F9", mimetype="image/png")]), tmp_path)

    assert len(result.generated_assets) == 1
    asset = result.generated_assets[0]
    assert asset.git_path == "assets/F9/0.png"
    assert asset.local_path.is_file()
    assert "![shot.png](assets/F9/0.png)" in result.extracted_markdown
    # The screenshot is the content, so the agent must be able to look at it.
    assert result.model_files == [asset.local_path]


def test_oversized_image_attachment_is_shrunk_to_the_long_edge_budget(tmp_path):
    from PIL import Image

    from doc2md.converter import MAX_EDGE

    huge = tmp_path / "huge.png"
    huge.write_bytes(_png_bytes(MAX_EDGE * 2, MAX_EDGE))

    result = _prepare(Source(kind="chat", files=[_file(huge, id="F9", mimetype="image/png")]), tmp_path)

    with Image.open(result.generated_assets[0].local_path) as stored:
        assert max(stored.size) == MAX_EDGE
