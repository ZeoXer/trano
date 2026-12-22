import json
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from doc2md.markdown import (
    build_publish_files,
    document_directory,
    sanitize_converted_markdown,
    slugify,
)
from doc2md.models import GeneratedAsset, OrganizedDocument, PipelineInput, Source, SourceFile


ROOT = "operations/journal/documents"


def organized(**overrides) -> OrganizedDocument:
    values = {
        "title": "Git worktree 筆記",
        "slug": "git-worktree-notes",
        "summary": "用 worktree 同時開多個分支。",
        "category": "note",
        "tags": ["git"],
        "body": "開頭段落。\n\n## 用法\n\n```sh\ngit worktree add ../x\n```",
        "source_notes": [],
    }
    values.update(overrides)
    return OrganizedDocument(**values)


def build(source: Source, document: OrganizedDocument, pipeline: PipelineInput, directory: str | None = None):
    return build_publish_files(
        job_id="0123456789abcdef0123456789abcdef",
        created_at="2026-11-14T03:00:00+00:00",
        source=source,
        organized=document,
        pipeline_input=pipeline,
        document_dir=directory or f"{ROOT}/2026/11/git-worktree-notes",
        model="test",
    )


def front_matter(content: bytes) -> dict:
    text = content.decode()
    return yaml.safe_load(text.split("---", 2)[1])


def test_bundle_has_article_source_assets_and_metadata_without_originals(tmp_path: Path):
    original = tmp_path / "deck.pptx"
    original.write_bytes(b"original deck")
    image = tmp_path / "0.png"
    image.write_bytes(b"png")
    source = Source(
        kind="file",
        reference="https://example.com/talk",
        text="講者說明",
        files=[SourceFile(id="source-1", name="deck.pptx", size=13, local_path=original)],
    )
    document = organized(body="開頭。\n\n![架構圖](assets/source-1/0.png)", source_notes=["第 3 頁無法轉換"])
    pipeline = PipelineInput(
        extracted_markdown="## 附件說明\n\n講者說明",
        generated_assets=[GeneratedAsset(local_path=image, git_path="assets/source-1/0.png")],
        warnings=["deck.pptx: table span"],
    )

    files, markdown_path = build(source, document, pipeline)
    by_path = {item.path: item.content for item in files}
    base = f"{ROOT}/2026/11/git-worktree-notes"

    assert markdown_path == f"{base}/index.md"
    assert set(by_path) == {
        f"{base}/index.md", f"{base}/source.md", f"{base}/assets/source-1/0.png", f"{base}/metadata.json",
    }
    assert not any("/originals/" in path for path in by_path)
    meta = front_matter(by_path[f"{base}/index.md"])
    assert meta == {
        "title": "Git worktree 筆記",
        "date": "2026-11-14",
        "category": "note",
        "tags": ["git"],
        "summary": "用 worktree 同時開多個分支。",
        "source": "https://example.com/talk",
        "source_kind": "file",
        "job_id": "0123456789abcdef0123456789abcdef",
    }
    body = by_path[f"{base}/index.md"].decode().split("---", 2)[2]
    assert body.strip() == document.body
    assert "第 3 頁無法轉換" not in body

    metadata = json.loads(by_path[f"{base}/metadata.json"])
    assert metadata["source"]["kind"] == "file"
    assert metadata["source"]["files"][0]["sha256"] is not None
    assert metadata["source"]["files"][0]["storage"] is None
    assert "repository_path" not in metadata["source"]["files"][0]
    assert metadata["output"]["source_notes"] == ["第 3 頁無法轉換"]
    assert metadata["output"]["warnings"] == ["deck.pptx: table span"]
    assert "lfs_bypassed" not in json.dumps(metadata)


def test_front_matter_escapes_quotes_and_newlines():
    document = organized(title='He said "hi"', summary='a "quoted"\nsummary')
    files, path = build(Source(kind="chat", text="x"), document, PipelineInput(extracted_markdown="x"))
    meta = front_matter(next(item.content for item in files if item.path == path))
    assert meta["title"] == 'He said "hi"'
    assert meta["summary"] == 'a "quoted" summary'


def test_publish_rejects_missing_generated_image():
    document = organized(body="![missing](assets/source-1/missing.png)")
    with pytest.raises(ValueError, match="missing image target"):
        build(Source(kind="chat", text="x"), document, PipelineInput(extracted_markdown="x"))


def test_directory_uses_slug_or_title_and_avoids_existing_notes():
    created = datetime.fromisoformat("2026-11-14T03:00:00+00:00")
    taken = {f"{ROOT}/2026/11/git-worktree-notes", f"{ROOT}/2026/11/git-worktree-notes-2"}

    assert document_directory(ROOT, created, organized(), taken.__contains__) == f"{ROOT}/2026/11/git-worktree-notes-3"
    assert document_directory(ROOT, created, organized(slug=None, title="Hello, World!")) == f"{ROOT}/2026/11/hello-world"
    assert slugify("！！") == "note"


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"body": "# Title again\n\ntext"}, "H1"),
        ({"slug": "Not Kebab"}, "slug"),
        ({"tags": ["Python"]}, "tag"),
        ({"category": "report"}, "category"),
        ({"summary": "   "}, "blank"),
        ({"key_points": []}, "Extra inputs"),
    ],
)
def test_organized_document_rejects_invalid_articles(overrides, message):
    with pytest.raises(ValidationError, match=message):
        organized(**overrides)


def test_h1_inside_code_block_is_allowed():
    document = organized(body="說明：\n\n```sh\n# a shell comment\necho hi\n```")
    assert "# a shell comment" in document.body


@pytest.mark.parametrize(
    "converted, expected",
    [
        (
            "- [<anydoc.LinkTarget object at 0x7db66cff0e30>]"
            "(<anydoc.LinkTarget object at 0x7db66cff0e30>)",
            "-",
        ),
        ("see [KPI slide](<anydoc.LinkTarget object at 0x7f00aabb1234>)", "see KPI slide"),
        ("value = <anydoc.LinkTarget object at 0x7f0011223344>", "value ="),
        ("![<anydoc.X object at 0x7f0011223344>](<anydoc.X object at 0x7f0011223344>)", ""),
    ],
)
def test_sanitize_removes_converter_object_reprs(converted, expected):
    assert sanitize_converted_markdown(converted).strip() == expected


@pytest.mark.parametrize(
    "converted",
    [
        "[原始素材](source.md)",
        "![shot](assets/source-1/0.png)",
        "[ext](https://example.com/a_b.html)",
        "text with <not an object> angle brackets",
    ],
)
def test_sanitize_leaves_real_links_untouched(converted):
    assert sanitize_converted_markdown(converted) == converted


def test_source_page_drops_converter_object_reprs():
    pipeline = PipelineInput(
        extracted_markdown=(
            "## KPI\n\n- [<anydoc.LinkTarget object at 0x7db66cff0e30>]"
            "(<anydoc.LinkTarget object at 0x7db66cff0e30>)\n- **FH - 64.49%**\n"
        )
    )
    files, _ = build(Source(kind="file", text="x"), organized(), pipeline)
    source_page = next(item.content.decode() for item in files if item.path.endswith("/source.md"))
    assert "object at 0x" not in source_page
    assert "**FH - 64.49%**" in source_page
