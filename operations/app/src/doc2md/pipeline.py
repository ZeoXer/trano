"""File routing and AnyDoc conversion stage."""

from __future__ import annotations

import hashlib
from pathlib import Path

from .converter import PdfTextExtractionError, convert, shrink_image_file
from .models import SOURCE_KIND_LABELS, GeneratedAsset, PipelineInput, Source


ANYDOC_EXTENSIONS = {".docx", ".pptx", ".xlsx", ".csv"}
PDF_EXTENSIONS = {".pdf"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def prepare_inputs(
    source: Source,
    generated_dir: Path,
    *,
    asset_git_root: str,
    asset_link_root: str,
) -> PipelineInput:
    markdown_parts: list[str] = []
    model_files: list[Path] = []
    generated_assets: list[GeneratedAsset] = []
    warnings: list[str] = []

    if not source.files and not source.text.strip():
        raise ValueError("來源沒有文字或附件")

    if source.text.strip():
        label = SOURCE_KIND_LABELS[source.kind]
        markdown_parts.append(f"## {label}\n\n{source.text.strip()}")

    for item in source.files:
        if item.local_path is None:
            raise ValueError(f"{item.name} 尚未下載")
        path = item.local_path
        suffix = path.suffix.lower()
        markdown_parts.append(f"## Attachment: {item.name}")
        if suffix in PDF_EXTENSIONS:
            try:
                result = convert(str(path))
            except PdfTextExtractionError as exc:
                markdown_parts.append(
                    f"（{item.name} 無法抽取文字，可能是掃描、純圖片、加密或損壞的 PDF。）"
                )
                warnings.append(
                    f"{item.name}: AnyDoc 無法抽取 PDF 文字，已交由多模態 Agent 判讀（{exc}）"
                )
            else:
                markdown_parts.append(result["markdown"])
                warnings.extend(result["warnings"])
            # AnyDoc provides deterministic text, while the original PDF lets
            # the multimodal agent inspect pages, images, charts, and layout.
            model_files.append(path)
        elif suffix in ANYDOC_EXTENSIONS:
            output_dir = generated_dir / item.id
            link_prefix = f"{asset_link_root}/{item.id}"
            result = convert(str(path), assets_dir=str(output_dir), link_prefix=link_prefix)
            markdown_parts.append(result["markdown"])
            warnings.extend(result["warnings"])
            for asset in result["assets"]:
                asset_path = output_dir / asset["file"]
                generated_assets.append(
                    GeneratedAsset(
                        local_path=asset_path,
                        git_path=f"{asset_git_root}/{item.id}/{asset['file']}",
                    )
                )
                if asset.get("model_readable"):
                    model_files.append(asset_path)
        elif suffix in IMAGE_EXTENSIONS:
            # A screenshot is already the content; there is nothing to extract.
            # Publish a size-limited copy and let the multimodal agent describe it.
            output_dir = generated_dir / item.id
            output_dir.mkdir(parents=True, exist_ok=True)
            asset_name = f"0{suffix}"
            asset_path = output_dir / asset_name
            result = shrink_image_file(str(path), str(asset_path))
            warnings.extend(result["warnings"])
            markdown_parts.append(f"![{item.name}]({asset_link_root}/{item.id}/{asset_name})")
            generated_assets.append(
                GeneratedAsset(
                    local_path=asset_path,
                    git_path=f"{asset_git_root}/{item.id}/{asset_name}",
                )
            )
            model_files.append(asset_path)
        else:
            raise ValueError(f"不支援的附件格式：{item.name}")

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
