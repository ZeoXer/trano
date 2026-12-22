"""Render an organized article and its converted source into a note bundle."""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Callable
from datetime import datetime
from string import Template
from urllib.parse import unquote, urlsplit

from .config import find_repo_root
from .models import OrganizedDocument, PipelineInput, PublishFile, Source
from .pipeline import sha256_file


PROMPT_VERSION = "organizing-rules-v2"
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
        return OBJECT_REPR_RE.sub("", match["text"]).strip()

    sanitized = OBJECT_REPR_LINK_RE.sub(_delink, markdown)
    return OBJECT_REPR_RE.sub("", sanitized)


RESOURCE_ROOT = find_repo_root(__file__) / "operations" / "resources"
DOCUMENT_TEMPLATE = Template((RESOURCE_ROOT / "document.md").read_text(encoding="utf-8"))
SOURCE_TEMPLATE = Template((RESOURCE_ROOT / "source.md").read_text(encoding="utf-8"))


def slugify(value: str) -> str:
    value = value.lower().strip()
    value = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", value)
    return value.strip("-")[:72].strip("-") or "note"


def document_directory(
    journal_root: str,
    created: datetime,
    organized: OrganizedDocument,
    exists: Callable[[str], bool] = lambda _path: False,
) -> str:
    """Pick a readable, unused ``YYYY/MM/<slug>`` directory for the article."""
    base = organized.slug or slugify(organized.title)
    prefix = f"{journal_root}/{created:%Y/%m}"
    candidate = f"{prefix}/{base}"
    suffix = 2
    while exists(candidate):
        candidate = f"{prefix}/{base}-{suffix}"
        suffix += 1
    return candidate


def build_publish_files(
    *,
    job_id: str,
    created_at: str,
    source: Source,
    organized: OrganizedDocument,
    pipeline_input: PipelineInput,
    document_dir: str,
    model: str,
    prompt_version: str = PROMPT_VERSION,
) -> tuple[list[PublishFile], str]:
    created = datetime.fromisoformat(created_at)
    markdown_path = f"{document_dir}/index.md"
    source_markdown_path = f"{document_dir}/source.md"
    markdown = DOCUMENT_TEMPLATE.substitute(
        title=_yaml(organized.title),
        date=created.date().isoformat(),
        category=_yaml(organized.category),
        tags=", ".join(f'"{_yaml(tag)}"' for tag in organized.tags),
        summary=_yaml(organized.summary),
        source=_yaml(source.reference),
        source_kind=source.kind,
        job_id=job_id,
        body=organized.body,
    ).strip() + "\n"
    source_markdown = SOURCE_TEMPLATE.substitute(
        title=_yaml(organized.title),
        date=created.date().isoformat(),
        source=_yaml(source.reference),
        job_id=job_id,
        converted_markdown=sanitize_converted_markdown(pipeline_input.extracted_markdown),
    ).strip() + "\n"

    files = [
        PublishFile(path=markdown_path, content=markdown.encode("utf-8")),
        PublishFile(path=source_markdown_path, content=source_markdown.encode("utf-8")),
    ]
    asset_paths = [
        f"{document_dir}/{_relative_asset_path(asset.git_path)}"
        for asset in pipeline_input.generated_assets
    ]
    files.extend(
        PublishFile(path=asset_path, content=asset.local_path.read_bytes())
        for asset_path, asset in zip(asset_paths, pipeline_input.generated_assets, strict=True)
    )
    # Original attachments are not stored in the repository. Their fingerprint is
    # kept so a copy stored elsewhere can be matched later; `storage` is filled in
    # once an external store exists.
    metadata = {
        "job_id": job_id,
        "source": {
            "kind": source.kind,
            "reference": source.reference,
            "captured_at": created_at,
            "files": [
                {
                    "id": item.id,
                    "name": item.name,
                    "mimetype": item.mimetype,
                    "bytes": item.size,
                    "sha256": sha256_file(item.local_path) if item.local_path else None,
                    "storage": None,
                }
                for item in source.files
            ],
        },
        "agent": {"model": model, "prompt_version": prompt_version},
        "output": {
            "markdown": markdown_path,
            "source_markdown": source_markdown_path,
            "assets": asset_paths,
            "source_notes": organized.source_notes,
            "warnings": pipeline_input.warnings,
        },
    }
    files.append(
        PublishFile(
            path=f"{document_dir}/metadata.json",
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


def _yaml(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _relative_asset_path(path: str) -> str:
    parts = [part for part in path.replace("\\", "/").split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError(f"invalid generated asset path: {path}")
    return "/".join(parts)
