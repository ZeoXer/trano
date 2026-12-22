"""Shared pipeline models."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .taxonomy import DocumentCategory


# Where the material came from. The value only labels the source; every kind
# goes through the same conversion and organization steps.
SourceKind = Literal["chat", "slack", "web", "file", "note"]
SOURCE_KIND_LABELS: dict[str, str] = {
    "chat": "對話紀錄",
    "slack": "Slack 討論",
    "web": "網頁內容",
    "file": "附件說明",
    "note": "筆記草稿",
}

SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
TAG_RE = re.compile(r"^[a-z0-9]+(?:[-.][a-z0-9]+)*$")
H1_RE = re.compile(r"^#[ \t]", re.MULTILINE)
FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,}).*?^[ \t]*\1[`~]*[ \t]*$", re.MULTILINE | re.DOTALL)


class SourceFile(BaseModel):
    id: str
    name: str
    mimetype: str = "application/octet-stream"
    size: int = 0
    local_path: Path | None = None


class Source(BaseModel):
    """A snapshot of the material handed to Trano by any agent interface."""

    kind: SourceKind = "chat"
    reference: str = ""
    text: str = ""
    files: list[SourceFile] = Field(default_factory=list)


class OrganizedDocument(BaseModel):
    """The agent's output: one blog-style article."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)
    slug: str | None = Field(
        default=None,
        max_length=80,
        description="Optional lowercase ASCII kebab-case URL slug; derived from the title when omitted",
    )
    summary: str = Field(min_length=1, max_length=300, description="One to three sentences shown in lists")
    category: DocumentCategory
    tags: list[str] = Field(default_factory=list, max_length=8)
    body: str = Field(
        min_length=1,
        description="The article in Markdown. Start with prose or ## headings; never repeat the title as # H1",
    )
    source_notes: list[str] = Field(default_factory=list)

    @field_validator("title", "summary")
    @classmethod
    def _single_line(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("slug")
    @classmethod
    def _slug(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if not SLUG_RE.fullmatch(value):
            raise ValueError("slug must be lowercase ASCII kebab-case, e.g. git-worktree-notes")
        return value

    @field_validator("tags")
    @classmethod
    def _tags(cls, value: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(tag.strip() for tag in value))
        for tag in cleaned:
            if not TAG_RE.fullmatch(tag):
                raise ValueError(f"tag must be short lowercase English, e.g. python: {tag!r}")
        return cleaned

    @field_validator("body")
    @classmethod
    def _body(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("body must not be blank")
        if H1_RE.search(FENCE_RE.sub("", value)):
            raise ValueError("body must not contain # H1 headings; the title is rendered separately")
        return value


class GeneratedAsset(BaseModel):
    local_path: Path
    git_path: str


class PipelineInput(BaseModel):
    extracted_markdown: str
    model_files: list[Path] = Field(default_factory=list)
    generated_assets: list[GeneratedAsset] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PublishFile(BaseModel):
    path: str
    content: bytes


class PublishResult(BaseModel):
    branch: str
    commit_sha: str
    document_path: str


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
