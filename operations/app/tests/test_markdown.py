from pathlib import Path

import pytest

from doc2md.markdown import build_publish_files, sanitize_converted_markdown
from doc2md.models import (
    ActionItem,
    ConversationEntry,
    GeneratedAsset,
    OrganizedDocument,
    PipelineInput,
    SourceFile,
    SourceConversation,
    SourceMessage,
)


def test_publish_files_include_original_attachment_and_metadata(tmp_path):
    raw = tmp_path / "secret.pdf"
    raw.write_bytes(b"raw-pdf")
    image = tmp_path / "0.png"
    image.write_bytes(b"png")
    message = SourceMessage(
        team_id="T1",
        channel_id="C1",
        timestamp="1.0",
        permalink="https://example.slack.com/archives/C1/p0000000001000000",
        files=[
            SourceFile(
                id="F1",
                name="secret.pdf",
                mimetype="application/pdf",
                size=7,
                download_url="https://files.slack.com/x",
                local_path=raw,
            )
        ],
    )
    organized = OrganizedDocument(
        title="測試文件",
        summary="摘要",
        category="incident",
        tags=["test"],
        key_points=["重點"],
        decisions=[],
        checklist_items=["部署前核對設定"],
        action_items=[ActionItem(text="處理")],
        risks=[],
        source_notes=[],
    )
    pipeline = PipelineInput(
        extracted_markdown="converted",
        generated_assets=[GeneratedAsset(local_path=image, git_path="assets/source-1/0.png")],
    )

    files, markdown_path = build_publish_files(
        job_id="abc123456789",
        created_at="2026-08-16T00:00:00+00:00",
        message=message,
        organized=organized,
        pipeline_input=pipeline,
        model="test-model",
        journal_root="journal/documents",
        source_type="slack_thread",
    )

    paths = {item.path for item in files}
    assert markdown_path in paths
    assert markdown_path == "journal/documents/2026/08/測試文件-abc12345/index.md"
    assert "journal/documents/2026/08/測試文件-abc12345/source.md" in paths
    assert "journal/documents/2026/08/測試文件-abc12345/assets/source-1/0.png" in paths
    assert "journal/documents/2026/08/測試文件-abc12345/originals/01-secret.pdf" in paths
    index = next(item.content for item in files if item.path == markdown_path).decode()
    source_page = next(item.content for item in files if item.path.endswith("/source.md")).decode()
    assert "converted" not in index
    assert "[查看完整轉換原文 →](source.md)" in index
    assert "converted" in source_page
    assert "exclude: true" not in source_page
    assert "[secret.pdf](originals/01-secret.pdf){ download }" in index
    assert "## 執行前檢查清單" in index
    assert "部署前核對設定" in index
    metadata = next(item.content for item in files if item.path.endswith("/metadata.json")).decode()
    assert '"raw_attachments_saved": true' in metadata
    assert '"repository_path": "journal/documents/2026/08/測試文件-abc12345/originals/01-secret.pdf"' in metadata
    assert '"retained_at": "2026-08-16T00:00:00+00:00"' in metadata
    assert '"source_markdown": "journal/documents/2026/08/測試文件-abc12345/source.md"' in metadata


def test_thread_metadata_records_snapshot_and_message_count():
    message = SourceConversation(
        team_id="T1",
        channel_id="C1",
        thread_timestamp="1.0",
        linked_timestamp="2.0",
        permalink="https://example.slack.com/thread",
        entries=[
            ConversationEntry(timestamp="1.0", text="root"),
            ConversationEntry(timestamp="2.0", text="reply"),
        ],
    )
    organized = OrganizedDocument(
        title="Thread",
        summary="Summary",
        category="reference",
        tags=[],
        key_points=[],
        decisions=[],
        action_items=[],
        risks=[],
        source_notes=[],
    )
    files, _ = build_publish_files(
        job_id="abc123456789",
        created_at="2026-08-20T00:00:00+00:00",
        message=message,
        organized=organized,
        pipeline_input=PipelineInput(extracted_markdown="conversation"),
        model="test-model",
        journal_root="journal/documents",
        source_type="slack_thread",
    )

    metadata = next(item.content for item in files if item.path.endswith("metadata.json")).decode()
    assert '"type": "slack_thread"' in metadata
    assert '"thread_timestamp": "1.0"' in metadata
    assert '"linked_message_timestamp": "2.0"' in metadata
    assert '"message_count": 2' in metadata
    assert '"snapshot_at": "2026-08-20T00:00:00+00:00"' in metadata


def test_pdf_text_and_original_pdf_are_both_published(text_pdf):
    message = SourceMessage(
        team_id="local",
        channel_id="local",
        timestamp="1.0",
        permalink="local://searchable.pdf",
        files=[
            SourceFile(
                id="F1",
                name="searchable.pdf",
                mimetype="application/pdf",
                size=text_pdf.stat().st_size,
                download_url="",
                local_path=text_pdf,
            )
        ],
    )
    organized = OrganizedDocument(
        title="PDF test",
        summary="Summary",
        category="reference",
        tags=["pdf"],
        key_points=[],
        decisions=[],
        action_items=[],
        risks=[],
        source_notes=[],
    )
    pipeline = PipelineInput(extracted_markdown="Operation PDF source text")

    files, _ = build_publish_files(
        job_id="pdf123456789",
        created_at="2026-08-21T00:00:00+00:00",
        message=message,
        organized=organized,
        pipeline_input=pipeline,
        model="interactive-agent",
        journal_root="journal/documents",
        source_type="local",
    )

    source_page = next(
        item.content.decode() for item in files if item.path.endswith("/source.md")
    )
    assert "Operation PDF source text" in source_page
    assert any(item.path.endswith("/originals/01-searchable.pdf") for item in files)


def test_publish_rejects_missing_generated_image():
    message = SourceMessage(
        team_id="local", channel_id="local", timestamp="1.0", permalink="local://test"
    )
    organized = OrganizedDocument(
        title="Missing image",
        summary="Summary",
        category="reference",
        tags=[],
        key_points=[],
        decisions=[],
        action_items=[],
        risks=[],
        source_notes=[],
    )
    with pytest.raises(ValueError, match="missing image target"):
        build_publish_files(
            job_id="missing123",
            created_at="2026-08-25T00:00:00+00:00",
            message=message,
            organized=organized,
            pipeline_input=PipelineInput(
                extracted_markdown="![missing](assets/source-1/missing.png)"
            ),
            model="test",
            journal_root="operations/journal/documents",
            source_type="local",
        )


@pytest.mark.parametrize(
    "converted, expected",
    [
        # The July Update failure: a repr in both the label and the target.
        (
            "- [<anydoc.LinkTarget object at 0x7db66cff0e30>]"
            "(<anydoc.LinkTarget object at 0x7db66cff0e30>)",
            "-",
        ),
        # A real label with an unusable target keeps the label as plain text.
        ("see [KPI slide](<anydoc.LinkTarget object at 0x7f00aabb1234>)", "see KPI slide"),
        # A bare repr outside a link is dropped too.
        ("value = <anydoc.LinkTarget object at 0x7f0011223344>", "value ="),
        ("![<anydoc.X object at 0x7f0011223344>](<anydoc.X object at 0x7f0011223344>)", ""),
    ],
)
def test_sanitize_removes_converter_object_reprs(converted, expected):
    assert sanitize_converted_markdown(converted).strip() == expected


@pytest.mark.parametrize(
    "converted",
    [
        "[查看完整轉換原文 →](source.md)",
        "![shot](assets/source-1/0.png)",
        "[ext](https://example.com/a_b.html)",
        "text with <not an object> angle brackets",
    ],
)
def test_sanitize_leaves_real_links_untouched(converted):
    assert sanitize_converted_markdown(converted) == converted


def test_source_page_drops_converter_object_reprs():
    message = SourceMessage(
        team_id="local", channel_id="local", timestamp="1.0", permalink="local://test"
    )
    organized = OrganizedDocument(
        title="July Update",
        summary="摘要",
        category="report",
        tags=[],
        key_points=[],
        decisions=[],
        action_items=[],
        risks=[],
        source_notes=[],
    )
    pipeline = PipelineInput(
        extracted_markdown=(
            "## KPI\n\n"
            "- [<anydoc.LinkTarget object at 0x7db66cff0e30>]"
            "(<anydoc.LinkTarget object at 0x7db66cff0e30>)\n"
            "- **FH - 64.49%**\n"
        )
    )

    files, _ = build_publish_files(
        job_id="july1234567",
        created_at="2026-09-01T00:00:00+00:00",
        message=message,
        organized=organized,
        pipeline_input=pipeline,
        model="test",
        journal_root="journal/documents",
        source_type="local",
    )

    source_page = next(
        item.content.decode() for item in files if item.path.endswith("/source.md")
    )
    assert "anydoc.LinkTarget" not in source_page
    assert "object at 0x" not in source_page
    assert "**FH - 64.49%**" in source_page
