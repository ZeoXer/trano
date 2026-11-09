"""File routing and AnyDoc conversion stage."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path

from .converter import PdfTextExtractionError, convert, shrink_image_file
from .models import GeneratedAsset, PipelineInput, SlackSource, SourceConversation, source_files


ANYDOC_EXTENSIONS = {".docx", ".pptx", ".xlsx", ".csv"}
PDF_EXTENSIONS = {".pdf"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def prepare_inputs(
    message: SlackSource,
    generated_dir: Path,
    *,
    asset_git_root: str,
    asset_link_root: str,
) -> PipelineInput:
    markdown_parts: list[str] = []
    model_files: list[Path] = []
    generated_assets: list[GeneratedAsset] = []
    warnings: list[str] = []

    if isinstance(message, SourceConversation):
        entries: list[str] = []
        for entry in message.entries:
            if not entry.text.strip() and not entry.files:
                continue
            author = entry.display_name or entry.user_id or "Unknown"
            body = entry.text.strip() or "（此訊息只有附件）"
            entries.append(f"### {_format_slack_timestamp(entry.timestamp)} — {author}\n\n{body}")
        if entries:
            markdown_parts.append("## Slack thread\n\n" + "\n\n".join(entries))
    elif message.text.strip():
        markdown_parts.append(f"## Slack message\n\n{message.text.strip()}")

    files = source_files(message)
    for source in files:
        if source.local_path is None:
            raise ValueError(f"{source.name} 尚未下載")
        path = source.local_path
        suffix = path.suffix.lower()
        markdown_parts.append(f"## Attachment: {source.name}")
        if suffix in PDF_EXTENSIONS:
            try:
                result = convert(str(path))
            except PdfTextExtractionError as exc:
                warning = (
                    f"{source.name}: AnyDoc 無法抽取 PDF 文字，"
                    f"已交由多模態 Agent 判讀（{exc}）"
                )
                markdown_parts.append(
                    f"（{source.name} 無法抽取文字，可能是掃描、純圖片、加密或損壞的 PDF。）"
                )
                warnings.append(warning)
            else:
                markdown_parts.append(result["markdown"])
                warnings.extend(result["warnings"])
            # AnyDoc provides deterministic text, while the original PDF lets
            # the multimodal agent inspect pages, images, charts, and layout.
            model_files.append(path)
        elif suffix in ANYDOC_EXTENSIONS:
            output_dir = generated_dir / source.id
            link_prefix = f"{asset_link_root}/{source.id}"
            result = convert(str(path), assets_dir=str(output_dir), link_prefix=link_prefix)
            markdown_parts.append(result["markdown"])
            warnings.extend(result["warnings"])
            for asset in result["assets"]:
                asset_path = output_dir / asset["file"]
                generated_assets.append(
                    GeneratedAsset(
                        local_path=asset_path,
                        git_path=f"{asset_git_root}/{source.id}/{asset['file']}",
                    )
                )
                if asset.get("model_readable"):
                    model_files.append(asset_path)
        elif suffix in IMAGE_EXTENSIONS:
            # A pasted screenshot is already the content; there is nothing to
            # extract. Publish it as a generated asset and let the multimodal
            # agent describe what the image actually shows.
            output_dir = generated_dir / source.id
            output_dir.mkdir(parents=True, exist_ok=True)
            asset_name = f"0{suffix}"
            asset_path = output_dir / asset_name
            result = shrink_image_file(str(path), str(asset_path))
            warnings.extend(result["warnings"])
            markdown_parts.append(
                f"![{source.name}]({asset_link_root}/{source.id}/{asset_name})"
            )
            generated_assets.append(
                GeneratedAsset(
                    local_path=asset_path,
                    git_path=f"{asset_git_root}/{source.id}/{asset_name}",
                )
            )
            model_files.append(asset_path)
        else:
            raise ValueError(f"不支援的附件格式：{source.name}")

    has_text = any(entry.text.strip() for entry in message.entries) if isinstance(
        message, SourceConversation
    ) else bool(message.text.strip())
    if not files and not has_text:
        raise ValueError("Slack 訊息沒有文字或附件")

    return PipelineInput(
        extracted_markdown="\n\n".join(markdown_parts).strip(),
        model_files=model_files,
        generated_assets=generated_assets,
        warnings=list(dict.fromkeys(warnings)),
    )


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _format_slack_timestamp(value: str) -> str:
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (TypeError, ValueError, OverflowError):
        return value
