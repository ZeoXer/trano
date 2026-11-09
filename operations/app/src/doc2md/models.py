"""Shared pipeline models."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .taxonomy import DocumentCategory


class SourceFile(BaseModel):
    id: str
    name: str
    mimetype: str = "application/octet-stream"
    size: int = 0
    download_url: str
    local_path: Path | None = None


class SourceMessage(BaseModel):
    team_id: str
    channel_id: str
    timestamp: str
    permalink: str
    text: str = ""
    files: list[SourceFile] = Field(default_factory=list)


class ConversationEntry(BaseModel):
    timestamp: str
    user_id: str = ""
    display_name: str = ""
    text: str = ""
    files: list[SourceFile] = Field(default_factory=list)


class SourceConversation(BaseModel):
    team_id: str
    channel_id: str
    thread_timestamp: str
    linked_timestamp: str
    permalink: str
    entries: list[ConversationEntry] = Field(default_factory=list)


SlackSource = SourceMessage | SourceConversation
SourceType = Literal["local", "slack_thread"]


def source_files(source: SlackSource) -> list[SourceFile]:
    if isinstance(source, SourceMessage):
        return source.files
    files: list[SourceFile] = []
    seen: set[str] = set()
    for entry in source.entries:
        for item in entry.files:
            if item.id not in seen:
                seen.add(item.id)
                files.append(item)
    return files


class ActionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    owner: str | None = None
    due_date: str | None = None


class OrganizedDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    summary: str
    category: DocumentCategory
    tags: list[str]
    key_points: list[str]
    decisions: list[str]
    checklist_items: list[str] = Field(default_factory=list)
    action_items: list[ActionItem]
    risks: list[str]
    source_notes: list[str]
    source_format: Literal["auto", "PPT", "PDF", "網頁", "Markdown", "Word", "Slack 討論", "混合來源"] = "auto"
    reading_mode: Literal["auto", "summary", "fulltext", "note"] = "summary"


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
    merge_request_url: str


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
