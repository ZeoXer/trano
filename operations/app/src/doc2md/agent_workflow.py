"""Agent-operated prepare, validate, and publish workflow.

This module never calls an AI API. The agent running the command, in whatever
interface it lives (Claude Code, a chat app, a Slack bot), reads the prepared
job and writes ``organized.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import shutil
import sys
from pathlib import Path

from .agent_jobs import load_agent_request, publish_agent_bundle, write_agent_bundle
from .config import Settings
from .filenames import safe_filename
from .models import OrganizedDocument, PublishResult, Source, SourceFile, utc_now
from .pipeline import prepare_inputs
from .providers.local_git import LocalGitPublisher


SOURCE_KINDS = ("chat", "slack", "web", "file", "note")


def prepare_agent_job(
    settings: Settings,
    paths: list[Path],
    *,
    text: str = "",
    kind: str = "chat",
    reference: str = "",
    job_id: str | None = None,
    created_at: str | None = None,
) -> Path:
    """Convert local files and create a job for the current agent to organize."""
    if kind not in SOURCE_KINDS:
        raise ValueError(f"不支援的來源類型：{kind}；可用：{', '.join(SOURCE_KINDS)}")
    if not paths and not text.strip():
        raise ValueError("請提供文字內容或至少一個附件")
    resolved_paths = [path.expanduser().resolve() for path in paths]
    for path in resolved_paths:
        if not path.is_file():
            raise ValueError(f"找不到本機檔案：{path}")
        if path.suffix.lower() not in settings.allowed_extensions:
            allowed = ", ".join(sorted(settings.allowed_extensions))
            raise ValueError(f"不支援的附件格式：{path.name}；允許格式：{allowed}")

    job_id = job_id or _source_job_id(kind, reference, text, resolved_paths)
    created_at = created_at or utc_now()
    job_dir = (settings.work_dir / "agent-jobs" / job_id).resolve()
    if job_dir.exists():
        raise ValueError(f"Agent job 已存在：{job_dir}")
    generated_dir = job_dir / "generated"
    generated_dir.mkdir(parents=True)
    originals_dir = job_dir / "originals"
    originals_dir.mkdir()
    try:
        files: list[SourceFile] = []
        for index, path in enumerate(resolved_paths, start=1):
            stored = originals_dir / f"{index:02d}-{safe_filename(path.name)}"
            shutil.copy2(path, stored)
            files.append(
                SourceFile(
                    id=f"source-{index}",
                    name=path.name,
                    mimetype=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                    size=stored.stat().st_size,
                    local_path=stored,
                )
            )
        source = Source(
            kind=kind,
            reference=reference.strip() or _local_reference(kind, resolved_paths),
            text=text,
            files=files,
        )
        pipeline_input = prepare_inputs(
            source,
            generated_dir,
            asset_git_root="assets",
            asset_link_root="assets",
        )
        write_agent_bundle(
            job_dir,
            job_id=job_id,
            created_at=created_at,
            source=source,
            pipeline_input=pipeline_input,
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
    publisher: LocalGitPublisher | None = None,
    keep_workdir: bool = False,
) -> PublishResult:
    """Validate a prepared job, render it, and commit it to the local checkout."""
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
        "slug": None,
        "summary": "",
        "category": "note",
        "tags": [],
        "body": "",
        "source_notes": [],
    }


def _local_reference(kind: str, paths: list[Path]) -> str:
    if paths:
        return "local://" + ",".join(path.name for path in paths)
    return f"local://{kind}"


def _source_job_id(kind: str, reference: str, text: str, paths: list[Path]) -> str:
    digest = hashlib.sha256()
    for part in (kind, reference.strip(), text):
        digest.update(part.encode("utf-8"))
        digest.update(b"\0")
    for path in paths:
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()[:32]


def doctor(settings: Settings) -> None:
    if shutil.which("git") is None:
        raise RuntimeError("Missing required command: git")
    try:
        import anydoc  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "Python dependencies are missing; install operations/app in its virtual environment"
        ) from exc


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Let the current agent turn material into a Trano note without an AI API key"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("doctor", help="verify runtime dependencies")

    prepare = subparsers.add_parser("prepare", help="convert material and create an agent job")
    prepare.add_argument("files", nargs="*", type=Path)
    prepare.add_argument(
        "--kind", choices=SOURCE_KINDS, default="chat",
        help="where the material came from (default: chat)",
    )
    prepare.add_argument("--text", "--message", dest="text", default="", help="inline source text")
    prepare.add_argument(
        "--text-file", "--message-file", dest="text_file", type=Path,
        help="UTF-8 Markdown file with the conversation, page text, or draft",
    )
    prepare.add_argument(
        "--reference", "--source-url", dest="reference", default="",
        help="URL or short description of where the material came from",
    )

    validate = subparsers.add_parser("validate", help="validate organized.json")
    validate.add_argument("job_dir", type=Path)

    publish = subparsers.add_parser("publish", help="validate and commit the note locally")
    publish.add_argument("job_dir", type=Path)
    publish.add_argument("--keep-workdir", action="store_true")

    args = parser.parse_args()
    settings = Settings.from_repo()
    if args.command == "doctor":
        doctor(settings)
        print("Trano runtime is ready")
    elif args.command == "prepare":
        text = args.text
        if args.text_file:
            if text:
                parser.error("use either --text or --text-file")
            text = args.text_file.read_text(encoding="utf-8")
        job_dir = prepare_agent_job(
            settings, args.files, text=text, kind=args.kind, reference=args.reference,
        )
        print(job_dir)
        print(f"下一步：閱讀 {job_dir / 'AGENT_TASK.md'}，完成 {job_dir / 'organized.json'}")
    elif args.command == "validate":
        organized = validate_agent_job(args.job_dir)
        print(f"valid: {organized.title} [{organized.category}]")
    else:
        result = publish_agent_job(settings, args.job_dir, keep_workdir=args.keep_workdir)
        print(f"committed {result.commit_sha[:12]} on {result.branch}: {result.document_path}")
        print("尚未 push；確認後再自行 git push。")


if __name__ == "__main__":
    try:
        main()
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
