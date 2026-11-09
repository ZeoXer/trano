from pathlib import Path

from doc2md.models import ConversationEntry, SourceConversation, SourceFile, SourceMessage
from doc2md.converter import PdfTextExtractionError
from doc2md.pipeline import prepare_inputs


FIXTURES = Path(__file__).with_name("fixtures")


def test_office_pipeline_extracts_assets_with_git_and_markdown_paths(tmp_path):
    source = FIXTURES / "rich.pptx"
    message = SourceMessage(
        team_id="T1",
        channel_id="C1",
        timestamp="1.0",
        permalink="https://example.slack.com/archives/C1/p0000000001000000",
        files=[
            SourceFile(
                id="F1",
                name="rich.pptx",
                mimetype="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                size=source.stat().st_size,
                download_url="https://files.slack.com/rich.pptx",
                local_path=source,
            )
        ],
    )

    result = prepare_inputs(
        message,
        tmp_path / "generated",
        asset_git_root="assets",
        asset_link_root="assets",
    )

    assert len(result.generated_assets) == 1
    assert result.generated_assets[0].git_path == "assets/F1/0.png"
    assert "assets/F1/0.png" in result.extracted_markdown
    assert source not in [item.local_path for item in result.generated_assets]


def test_thread_pipeline_preserves_conversation_order_and_attachment(tmp_path):
    attachment = tmp_path / "notes.csv"
    attachment.write_text("message\nattachment body\n", encoding="utf-8")
    source = SourceFile(
        id="F1",
        name="notes.csv",
        mimetype="text/csv",
        size=attachment.stat().st_size,
        download_url="https://files.slack.com/notes.csv",
        local_path=attachment,
    )
    conversation = SourceConversation(
        team_id="T1",
        channel_id="C1",
        thread_timestamp="1723000000.000001",
        linked_timestamp="1723000001.000001",
        permalink="https://example.slack.com/thread",
        entries=[
            ConversationEntry(
                timestamp="1723000000.000001", display_name="Alice", text="root", files=[source]
            ),
            ConversationEntry(
                timestamp="1723000001.000001", display_name="Bob", text="reply"
            ),
        ],
    )

    result = prepare_inputs(
        conversation,
        tmp_path / "generated",
        asset_git_root="assets",
        asset_link_root="assets",
    )

    assert "## Slack thread" in result.extracted_markdown
    assert "Alice\n\nroot" in result.extracted_markdown
    assert "Bob\n\nreply" in result.extracted_markdown
    assert result.extracted_markdown.index("root") < result.extracted_markdown.index("reply")
    assert "## Attachment: notes.csv" in result.extracted_markdown
    assert "attachment body" in result.extracted_markdown


def test_pdf_pipeline_extracts_text_and_keeps_original_for_multimodal_agent(
    text_pdf, tmp_path
):
    source = SourceFile(
        id="F1",
        name="searchable.pdf",
        mimetype="application/pdf",
        size=text_pdf.stat().st_size,
        download_url="",
        local_path=text_pdf,
    )
    message = SourceMessage(
        team_id="local",
        channel_id="local",
        timestamp="1.0",
        permalink="local://searchable.pdf",
        files=[source],
    )

    result = prepare_inputs(
        message,
        tmp_path / "generated",
        asset_git_root="assets",
        asset_link_root="assets",
    )

    assert "Operation PDF source text" in result.extracted_markdown
    assert result.model_files == [text_pdf]
    assert result.generated_assets == []
    assert result.warnings == []


def test_pdf_pipeline_falls_back_to_agent_when_text_extraction_fails(
    monkeypatch, tmp_path
):
    pdf = tmp_path / "scanned.pdf"
    pdf.write_bytes(b"%PDF-scanned")
    source = SourceFile(
        id="F1",
        name="scanned.pdf",
        mimetype="application/pdf",
        size=pdf.stat().st_size,
        download_url="",
        local_path=pdf,
    )
    message = SourceMessage(
        team_id="local",
        channel_id="local",
        timestamp="1.0",
        permalink="local://scanned.pdf",
        files=[source],
    )

    def fail_conversion(*args, **kwargs):
        raise PdfTextExtractionError("image-only PDF")

    monkeypatch.setattr("doc2md.pipeline.convert", fail_conversion)
    result = prepare_inputs(
        message,
        tmp_path / "generated",
        asset_git_root="assets",
        asset_link_root="assets",
    )

    assert "無法抽取文字" in result.extracted_markdown
    assert result.model_files == [pdf]
    assert "多模態 Agent" in result.warnings[0]

def _png_bytes(width: int, height: int) -> bytes:
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (width, height), "red").save(buffer, "PNG")
    return buffer.getvalue()


def _image_message(path: Path) -> SourceMessage:
    return SourceMessage(
        team_id="T1",
        channel_id="C1",
        timestamp="1.0",
        permalink="https://example.slack.com/archives/C1/p0000000001000000",
        files=[
            SourceFile(
                id="F9",
                name=path.name,
                mimetype="image/png",
                size=path.stat().st_size,
                download_url="https://files.slack.com/shot.png",
                local_path=path,
            )
        ],
    )


def test_image_attachment_is_published_as_asset_and_sent_to_the_model(tmp_path):
    source = tmp_path / "shot.png"
    source.write_bytes(_png_bytes(40, 30))

    result = prepare_inputs(
        _image_message(source),
        tmp_path / "generated",
        asset_git_root="assets",
        asset_link_root="assets",
    )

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

    source = tmp_path / "huge.png"
    source.write_bytes(_png_bytes(MAX_EDGE * 2, MAX_EDGE))

    result = prepare_inputs(
        _image_message(source),
        tmp_path / "generated",
        asset_git_root="assets",
        asset_link_root="assets",
    )

    with Image.open(result.generated_assets[0].local_path) as stored:
        assert max(stored.size) == MAX_EDGE
