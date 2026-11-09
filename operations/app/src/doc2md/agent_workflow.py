"""Agent-operated prepare, validate, and publish workflow.

This module never calls an AI API. The interactive agent running the command is
responsible for reading the prepared job and writing ``organized.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import shutil
import sys
from datetime import datetime
from pathlib import Path

from .agent_jobs import load_agent_request, publish_agent_bundle, write_agent_bundle
from .config import Settings
from .filenames import safe_filename
from .models import OrganizedDocument, PublishResult, SourceFile, SourceMessage, utc_now
from .pipeline import prepare_inputs
from .providers.repo import RepoPublisher


def prepare_agent_job(
    settings: Settings,
    paths: list[Path],
    *,
    message_text: str = "",
    source_url: str = "",
    job_id: str | None = None,
    created_at: str | None = None,
) -> Path:
    """Convert local files and create a reviewable job for the current agent."""
    if not paths and not message_text.strip():
        raise ValueError("請提供 thread 內容或至少一個附件")
    resolved_paths = [path.expanduser().resolve() for path in paths]
    for path in resolved_paths:
        if not path.is_file():
            raise ValueError(f"找不到本機檔案：{path}")
        if path.suffix.lower() not in settings.allowed_extensions:
            allowed = ", ".join(sorted(settings.allowed_extensions))
            raise ValueError(f"不支援的附件格式：{path.name}；允許格式：{allowed}")

    job_id = job_id or _source_job_id(source_url, message_text, resolved_paths)
    created_at = created_at or utc_now()
    created = datetime.fromisoformat(created_at)
    job_dir = (settings.work_dir / "agent-jobs" / job_id).resolve()
    if job_dir.exists():
        raise ValueError(f"Agent job 已存在：{job_dir}")
    generated_dir = job_dir / "generated"
    generated_dir.mkdir(parents=True)
    originals_dir = job_dir / "originals"
    originals_dir.mkdir()
    source_files: list[SourceFile] = []
    for index, path in enumerate(resolved_paths, start=1):
        stored = originals_dir / f"{index:02d}-{safe_filename(path.name)}"
        shutil.copy2(path, stored)
        source_files.append(
            SourceFile(
                id=f"source-{index}",
                name=path.name,
                mimetype=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                size=stored.stat().st_size,
                download_url="",
                local_path=stored,
            )
        )
    source_reference = source_url.strip() or (
        "local://" + ",".join(path.name for path in resolved_paths)
        if resolved_paths
        else "local://thread"
    )
    message = SourceMessage(
        team_id="local",
        channel_id="local",
        timestamp=str(created.timestamp()),
        permalink=source_reference,
        text=message_text,
        files=source_files,
    )

    try:
        pipeline_input = prepare_inputs(
            message,
            generated_dir,
            asset_git_root="assets",
            asset_link_root="assets",
        )
        write_agent_bundle(
            job_dir,
            job_id=job_id,
            created_at=created_at,
            source_type="slack_thread" if source_url.strip() else "local",
            message=message,
            pipeline_input=pipeline_input,
            context=message_text,
        )
        (job_dir / "organized.template.json").write_text(
            json.dumps(_organized_template(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return job_dir
    except Exception:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise


def validate_agent_job(job_dir: Path) -> OrganizedDocument:
    """Validate the current agent's structured output."""
    resolved = job_dir.expanduser().resolve()
    load_agent_request(resolved)
    output = resolved / "organized.json"
    if not output.is_file():
        raise ValueError(f"找不到 Agent 輸出：{output}")
    return OrganizedDocument.model_validate_json(output.read_text(encoding="utf-8"))


def publish_agent_job(
    settings: Settings,
    job_dir: Path,
    *,
    publisher: RepoPublisher | None = None,
    keep_workdir: bool = False,
) -> PublishResult:
    """Validate a prepared job, render it, and create a GitLab merge request."""
    resolved = job_dir.expanduser().resolve()
    organized = validate_agent_job(resolved)
    return publish_agent_bundle(
        settings,
        resolved,
        organized,
        publisher=publisher,
        keep_workdir=keep_workdir,
    )


def _organized_template() -> dict[str, object]:
    return {
        "title": "",
        "summary": "",
        "category": "reference",
        "tags": [],
        "key_points": [],
        "decisions": [],
        "checklist_items": [],
        "action_items": [],
        "risks": [],
        "source_notes": [],
    }


def _source_job_id(source_url: str, message_text: str, paths: list[Path]) -> str:
    digest = hashlib.sha256()
    digest.update(source_url.strip().encode("utf-8"))
    digest.update(b"\0")
    digest.update(message_text.encode("utf-8"))
    for path in paths:
        digest.update(b"\0")
        digest.update(path.name.encode("utf-8"))
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()[:32]


def doctor(settings: Settings) -> None:
    missing = [command for command in ("git", "glab") if shutil.which(command) is None]
    if missing:
        raise RuntimeError("Missing required command(s): " + ", ".join(missing))
    try:
        import anydoc  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "Python dependencies are missing; install operations/app in its virtual environment"
        ) from exc


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Let the current local agent organize documents without an AI API key"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("doctor", help="verify repository Agent runtime dependencies")

    prepare = subparsers.add_parser("prepare", help="convert files and create an agent job")
    prepare.add_argument("files", nargs="*", type=Path)
    prepare.add_argument("--message", default="", help="optional context for the agent")
    prepare.add_argument("--message-file", type=Path, help="UTF-8 Slack thread transcript")
    prepare.add_argument("--source-url", default="", help="Slack thread permalink")

    validate = subparsers.add_parser("validate", help="validate organized.json")
    validate.add_argument("job_dir", type=Path)

    publish = subparsers.add_parser("publish", help="validate and publish a GitLab MR")
    publish.add_argument("job_dir", type=Path)
    publish.add_argument("--keep-workdir", action="store_true")

    args = parser.parse_args()
    settings = Settings.from_repo()
    if args.command == "doctor":
        doctor(settings)
        print("Operations Journal runtime is ready")
    elif args.command == "prepare":
        message = args.message
        if args.message_file:
            if message:
                parser.error("use either --message or --message-file")
            message = args.message_file.read_text(encoding="utf-8")
        job_dir = prepare_agent_job(
            settings,
            args.files,
            message_text=message,
            source_url=args.source_url,
        )
        print(job_dir)
        print(f"下一步：閱讀 {job_dir / 'AGENT_TASK.md'}，完成 {job_dir / 'organized.json'}")
    elif args.command == "validate":
        organized = validate_agent_job(args.job_dir)
        print(f"valid: {organized.title} [{organized.category}]")
    else:
        result = publish_agent_job(
            settings, args.job_dir, keep_workdir=args.keep_workdir
        )
        print(result.merge_request_url)


if __name__ == "__main__":
    try:
        main()
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
