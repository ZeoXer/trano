"""Render organized data into reviewable Markdown."""

from __future__ import annotations

import json
import posixpath
import re
from datetime import datetime
from pathlib import Path
from string import Template
from urllib.parse import unquote, urlsplit

from .config import find_repo_root
from .filenames import safe_filename
from .models import (
    OrganizedDocument,
    PipelineInput,
    PublishFile,
    SlackSource,
    SourceConversation,
    SourceMessage,
    SourceType,
    source_files,
)
from .pipeline import sha256_file


PROMPT_VERSION = "organizing-rules-v1"
IMAGE_LINK_RE = re.compile(r"!\[[^\]]*\]\(\s*<?([^)>\s]+)>?(?:\s+[^)]*)?\)")
FENCED_CODE_RE = re.compile(r"(?:```|~~~).*?(?:```|~~~)", re.DOTALL)
# Converters can leak a Python repr (e.g. "<anydoc.LinkTarget object at 0x7f...>")
# where a URL or label belongs. MkDocs runs with --strict, so such a link becomes a
# "target is not found" warning and fails the Pages build.
OBJECT_REPR_RE = re.compile(r"<[A-Za-z_][\w.]* object at 0x[0-9A-Fa-f]+>")
OBJECT_REPR_LINK_RE = re.compile(
    r"!?\[(?P<text>[^\]]*)\]\(\s*<?(?P<target>[A-Za-z_][\w.]* object at 0x[0-9A-Fa-f]+)>?\s*\)"
)


def sanitize_converted_markdown(markdown: str) -> str:
    """Drop converter object reprs that would break the strict MkDocs build.

    A link whose target is a repr cannot resolve, so it degrades to its label text;
    a bare repr left anywhere else is removed. Real links are untouched.
    """

    def _delink(match: re.Match[str]) -> str:
        text = OBJECT_REPR_RE.sub("", match["text"]).strip()
        return text

    sanitized = OBJECT_REPR_LINK_RE.sub(_delink, markdown)
    return OBJECT_REPR_RE.sub("", sanitized)


RESOURCE_ROOT = find_repo_root(__file__) / "operations" / "resources"
DOCUMENT_TEMPLATE = Template((RESOURCE_ROOT / "document.md").read_text(encoding="utf-8"))
SOURCE_TEMPLATE = Template((RESOURCE_ROOT / "source.md").read_text(encoding="utf-8"))


def slugify(value: str) -> str:
    value = value.lower().strip()
    value = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", value)
    return value.strip("-")[:72] or "document"


def build_publish_files(
    *,
    job_id: str,
    created_at: str,
    message: SlackSource,
    organized: OrganizedDocument,
    pipeline_input: PipelineInput,
    model: str,
    prompt_version: str = PROMPT_VERSION,
    journal_root: str,
    source_type: SourceType,
    binary_storage: str = "git_blob",
) -> tuple[list[PublishFile], str]:
    created = datetime.fromisoformat(created_at)
    slug = slugify(organized.title)
    document_dir = f"{journal_root}/{created:%Y/%m}/{slug}-{job_id[:8]}"
    markdown_path = f"{document_dir}/index.md"
    source_markdown_path = f"{document_dir}/source.md"
    original_files = source_files(message)
    original_paths = [
        f"{document_dir}/originals/{index:02d}-{safe_filename(item.name)}"
        for index, item in enumerate(original_files, start=1)
    ]
    markdown = DOCUMENT_TEMPLATE.substitute(
        title=_yaml(organized.title),
        date=created.date().isoformat(),
        category=_yaml(organized.category),
        tags=", ".join(f'"{_yaml(tag)}"' for tag in organized.tags),
        source=_yaml(message.permalink),
        job_id=job_id,
        source_format=_yaml(organized.source_format),
        reading_mode=organized.reading_mode,
        summary=organized.summary,
        key_points_section=_section_text("重點", organized.key_points),
        decisions_section=_section_text("決策", organized.decisions),
        checklist_section=_checklist_text(organized.checklist_items),
        action_items_section=_action_items_text(organized.action_items),
        risks_section=_section_text("風險", organized.risks),
        source_notes_section=_section_text("來源備註", organized.source_notes),
        warnings_section=_section_text("轉換警告", pipeline_input.warnings),
        originals_section=_originals_text(original_files, original_paths),
    ).strip() + "\n"
    source_markdown = SOURCE_TEMPLATE.substitute(
        title=_yaml(organized.title),
        date=created.date().isoformat(),
        source=_yaml(message.permalink),
        job_id=job_id,
        converted_markdown=sanitize_converted_markdown(pipeline_input.extracted_markdown),
    ).strip() + "\n"

    files = [
        PublishFile(path=markdown_path, content=markdown.encode("utf-8")),
        PublishFile(path=source_markdown_path, content=source_markdown.encode("utf-8")),
    ]
    asset_paths = [f"{document_dir}/{_relative_asset_path(asset.git_path)}" for asset in pipeline_input.generated_assets]
    files.extend(
        PublishFile(path=asset_path, content=asset.local_path.read_bytes())
        for asset_path, asset in zip(asset_paths, pipeline_input.generated_assets, strict=True)
    )
    for item, original_path in zip(original_files, original_paths, strict=True):
        if item.local_path is None or not item.local_path.is_file():
            raise FileNotFoundError(f"Original attachment is unavailable: {item.name}")
        files.append(PublishFile(path=original_path, content=item.local_path.read_bytes()))
    metadata_path = f"{document_dir}/metadata.json"
    source_metadata = {
        "type": source_type,
        "reference": message.permalink,
        "files": [
            {
                "id": item.id,
                "name": item.name,
                "mimetype": item.mimetype,
                "bytes": item.size,
                "sha256": sha256_file(item.local_path) if item.local_path else None,
                "repository_path": original_path,
                "retained_at": created_at,
            }
            for item, original_path in zip(original_files, original_paths, strict=True)
        ],
    }
    if source_type == "slack_thread":
        source_metadata.update(
            {
                "type": "slack_thread",
                "slack_permalink": message.permalink,
                "snapshot_at": created_at,
            }
        )
        if isinstance(message, SourceConversation):
            source_metadata.update(
                {
                    "team_id": message.team_id,
                    "channel_id": message.channel_id,
                    "thread_timestamp": message.thread_timestamp,
                    "linked_message_timestamp": message.linked_timestamp,
                    "message_count": len(message.entries),
                }
            )
        elif not isinstance(message, SourceMessage):  # pragma: no cover - type guard
            raise TypeError(f"Unsupported Slack source: {type(message).__name__}")
    metadata = {
        "job_id": job_id,
        "source": source_metadata,
        "agent": {"model": model, "prompt_version": prompt_version},
        "output": {
            "markdown": markdown_path,
            "source_markdown": source_markdown_path,
            "assets": asset_paths,
            "originals": original_paths,
            "warnings": pipeline_input.warnings,
            "raw_attachments_saved": True,
            "binary_storage": binary_storage,
            "lfs_bypassed": binary_storage == "git_blob",
        },
    }
    files.append(
        PublishFile(
            path=metadata_path,
            content=(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
    )
    validate_publish_image_links(files)
    return files, markdown_path


def validate_publish_image_links(files: list[PublishFile]) -> None:
    """Ensure generated Markdown cannot reference a missing local image."""
    available = {file.path for file in files}
    for file in files:
        if not file.path.endswith(".md"):
            continue
        content = FENCED_CODE_RE.sub("", file.content.decode("utf-8"))
        base = posixpath.dirname(file.path)
        for match in IMAGE_LINK_RE.finditer(content):
            raw_target = match.group(1).strip()
            parsed = urlsplit(raw_target)
            if parsed.scheme or raw_target.startswith(("#", "//")):
                continue
            target = unquote(parsed.path)
            if not target:
                continue
            resolved = posixpath.normpath(posixpath.join(base, target))
            if resolved.startswith("../") or resolved not in available:
                raise ValueError(f"{file.path}: missing image target: {raw_target}")


def _section_text(title: str, items: list[str]) -> str:
    if not items:
        return ""
    return "\n\n## " + title + "\n\n" + "\n".join(f"- {item}" for item in items)


def _action_items_text(items: list) -> str:
    if not items:
        return ""
    lines = ["", "", "## 待辦", ""]
    for item in items:
        suffix = ""
        if item.owner:
            suffix += f"（負責人：{item.owner}"
            suffix += f"；期限：{item.due_date}" if item.due_date else ""
            suffix += "）"
        elif item.due_date:
            suffix = f"（期限：{item.due_date}）"
        lines.append(f"- [ ] {item.text}{suffix}")
    return "\n".join(lines)


def _checklist_text(items: list[str]) -> str:
    if not items:
        return ""
    lines = ["", "", "## 執行前檢查清單", "", '!!! note "參考清單"', "    這些項目是每次執行時應重新確認的步驟，不代表可持續追蹤的任務狀態。", ""]
    lines.extend(f"- {item}" for item in items)
    return "\n".join(lines)


def _yaml(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _relative_asset_path(path: str) -> str:
    parts = [part for part in path.replace("\\", "/").split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError(f"invalid generated asset path: {path}")
    return "/".join(parts)


def _originals_text(items: list, paths: list[str]) -> str:
    if not items:
        return ""
    lines = ["", "", "### 原始附件", ""]
    for item, path in zip(items, paths, strict=True):
        relative = "originals/" + Path(path).name
        label = item.name.replace("[", "\\[").replace("]", "\\]")
        lines.append(f"- [{label}]({relative}){{ download }} — {item.size:,} bytes")
    return "\n".join(lines)
