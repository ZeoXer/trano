"""Persistent job bundles shared by the worker and external AI agents."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from string import Template

from .config import Settings, find_repo_root
from .markdown import build_publish_files
from .models import (
    GeneratedAsset,
    OrganizedDocument,
    PipelineInput,
    PublishResult,
    SlackSource,
    SourceConversation,
    SourceMessage,
    SourceType,
    source_files,
)
from .pipeline import sha256_file
from .providers.repo import RepoPublisher
from .taxonomy import CATEGORY_DEFINITIONS


WORKFLOW_VERSION = 2
AGENT_ID = "repo-agent"
RULES_VERSION = "organizing-rules-v1"
RESOURCE_ROOT = find_repo_root(__file__) / "operations" / "resources"
TASK_TEMPLATE = Template((RESOURCE_ROOT / "agent_task.md").read_text(encoding="utf-8"))
ORGANIZING_RULES = (RESOURCE_ROOT / "organizing_rules.md").read_text(encoding="utf-8").strip()


def write_agent_bundle(
    job_dir: Path,
    *,
    job_id: str,
    created_at: str,
    source_type: SourceType,
    message: SlackSource,
    pipeline_input: PipelineInput,
    context: str = "",
) -> Path:
    """Persist converted input and a stable private copy of source attachments."""
    resolved = job_dir.resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    (resolved / "extracted.md").write_text(
        pipeline_input.extracted_markdown.rstrip() + "\n", encoding="utf-8"
    )
    (resolved / "organized-document.schema.json").write_text(
        json.dumps(OrganizedDocument.model_json_schema(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    request = {
        "workflow_version": WORKFLOW_VERSION,
        "job_id": job_id,
        "created_at": created_at,
        "source_type": source_type,
        "message_type": "conversation" if isinstance(message, SourceConversation) else "message",
        "message": message.model_dump(mode="json"),
        "pipeline": {
            "warnings": pipeline_input.warnings,
            "model_files": [_stored_path(path, resolved) for path in pipeline_input.model_files],
            "generated_assets": [
                {
                    "local_path": _stored_path(asset.local_path, resolved),
                    "git_path": asset.git_path,
                }
                for asset in pipeline_input.generated_assets
            ],
        },
        "originals": [
            {
                "id": item.id,
                "name": item.name,
                "bytes": item.size,
                "sha256": sha256_file(item.local_path) if item.local_path else None,
            }
            for item in source_files(message)
        ],
    }
    (resolved / "request.json").write_text(
        json.dumps(request, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    categories = "\n".join(
        f'- `{item["value"]}`: {item["description"]}' for item in CATEGORY_DEFINITIONS
    )
    visual_inputs = "\n".join(
        f"- file {index}: `{Path(value).name}`"
        for index, value in enumerate(request["pipeline"]["model_files"])
    ) or "- None"
    (resolved / "AGENT_TASK.md").write_text(
        TASK_TEMPLATE.substitute(
            job_id=job_id,
            source_reference=message.permalink,
            message_text=context or "None",
            model_files=visual_inputs,
            rules=ORGANIZING_RULES,
            categories=categories,
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    return resolved


def load_agent_request(job_dir: Path) -> dict:
    request_file = job_dir.resolve() / "request.json"
    if not request_file.is_file():
        raise ValueError("Agent job is not prepared")
    request = json.loads(request_file.read_text(encoding="utf-8"))
    if request.get("workflow_version") != WORKFLOW_VERSION:
        raise ValueError("Unsupported agent workflow version")
    if request.get("source_type") not in ("local", "slack_thread"):
        raise ValueError("Unsupported source type")
    return request


def publish_agent_bundle(
    settings: Settings,
    job_dir: Path,
    organized: OrganizedDocument,
    *,
    publisher: RepoPublisher | None = None,
    keep_workdir: bool = False,
) -> PublishResult:
    resolved = job_dir.resolve()
    request = load_agent_request(resolved)
    message_type = request.get("message_type", "message")
    message: SlackSource = (
        SourceConversation.model_validate(request["message"])
        if message_type == "conversation"
        else SourceMessage.model_validate(request["message"])
    )
    original_root = (resolved / "originals").resolve()
    expected_originals = {item["id"]: item for item in request.get("originals", [])}
    for item in source_files(message):
        if item.local_path is None:
            raise ValueError(f"Original attachment path is missing: {item.name}")
        path = item.local_path.resolve()
        if original_root not in path.parents:
            raise ValueError("Original attachment is outside the job originals directory")
        if not path.is_file():
            raise FileNotFoundError(path)
        expected = expected_originals.get(item.id)
        if not expected or expected.get("sha256") != sha256_file(path):
            raise ValueError(f"Original attachment hash mismatch: {item.name}")
    generated_root = (resolved / "generated").resolve()
    generated_assets: list[GeneratedAsset] = []
    for item in request["pipeline"]["generated_assets"]:
        path = _resolved_stored_path(str(item["local_path"]), resolved)
        if path != generated_root and generated_root not in path.parents:
            raise ValueError("Generated asset is outside the generated directory")
        if not path.is_file():
            raise FileNotFoundError(path)
        generated_assets.append(GeneratedAsset(local_path=path, git_path=item["git_path"]))
    pipeline_input = PipelineInput(
        extracted_markdown=(resolved / "extracted.md").read_text(encoding="utf-8").strip(),
        generated_assets=generated_assets,
        warnings=request["pipeline"]["warnings"],
    )
    files, markdown_path = build_publish_files(
        job_id=request["job_id"],
        created_at=request["created_at"],
        message=message,
        organized=organized,
        pipeline_input=pipeline_input,
        model=AGENT_ID,
        prompt_version=RULES_VERSION,
        journal_root=settings.journal_root,
        source_type=request["source_type"],
        binary_storage=settings.binary_storage,
    )
    publisher = publisher or RepoPublisher(
        repo_root=settings.repo_root,
        target_branch=settings.target_branch,
        allowed_root=settings.journal_root,
        binary_storage=settings.binary_storage,
    )
    output_list = "\n".join(f"- `{file.path}`" for file in files)
    result = publisher.publish(
        job_id=request["job_id"],
        branch_prefix=settings.branch_prefix,
        title=f"docs: {organized.title}",
        description=(
            "Generated by the repository agent workflow.\n\n"
            f"Source: `{message.permalink}`\n\n"
            f"Main document: `{markdown_path}`\n\n"
            f"Files:\n{output_list}\n\n"
            f"Agent: `{AGENT_ID}`\n"
            f"Warnings: {len(pipeline_input.warnings)}\n"
            "Raw attachments saved: `true`\n\n"
            "Binary attachments and assets are stored as ordinary Git blobs.\n"
            "lfs_bypassed: `true`\n\n"
            "This Merge Request requires human review and is not automatically merged."
        ),
        files=files,
    )
    if not keep_workdir:
        shutil.rmtree(resolved)
    return result


def _stored_path(path: Path, job_dir: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(job_dir).as_posix()
    except ValueError:
        return str(resolved)


def _resolved_stored_path(value: str, job_dir: Path) -> Path:
    path = Path(value)
    return path.resolve() if path.is_absolute() else (job_dir / path).resolve()
