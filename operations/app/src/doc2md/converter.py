"""doc2md 轉換核心——把 Office 文件轉成 Markdown，內嵌圖片存成獨立檔案。

給 agent 調用用。Markdown 走 stdout，圖片寫到 --assets-dir，
Markdown 裡的圖片連結用 --link-prefix 組出來。

為什麼資源目錄與連結前綴要分開傳：
    md   會住在  journal/documents/2026/08/<document>/index.md
    圖片 會住在  journal/documents/2026/08/<document>/assets/0.png
    所以 md 裡的連結是 assets/0.png。

範例：
    doc2md slides.pptx
    doc2md slides.pptx \\
        --assets-dir  journal/documents/2026/08/example/assets \\
        --link-prefix assets
    doc2md slides.pptx --manifest        # 只輸出 JSON 摘要，不輸出 markdown

注意：
    文字型 PDF 使用 AnyDoc 抽取 Markdown；PDF 原檔仍應同時交給多模態模型，
    讓模型判讀頁面、圖片與圖表。Office 系格式則會建立 document model 並抽出資產：
    doc/docx/docm · ppt/pptx/pptm/pps/pot/ppsx/ppsm · xls/xlsx/xlsm/xlsb
    odt/ods/odp · rtf · epub · csv

    掃描或純圖片 PDF 無法由 AnyDoc 抽取文字（AnyDoc 不做 OCR），應交給模型讀。

離開碼：
    0  成功
    1  轉換失敗（格式不支援、加密、檔案損壞）
    2  用法錯誤
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys


class PdfTextExtractionError(RuntimeError):
    """AnyDoc could not extract meaningful text from a PDF."""


class SourceFormatError(ValueError):
    """File content does not match its allowlisted extension."""


EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/bmp": "bmp",
    "image/tiff": "tiff",
    "image/svg+xml": "svg",
    "image/x-emf": "emf",
    "image/x-wmf": "wmf",
    "image/vnd.microsoft.icon": "ico",
}

# 多模態模型讀得懂的格式。EMF/WMF 是向量格式，讀不了，只存檔。
MODEL_READABLE = {"image/png", "image/jpeg", "image/gif", "image/webp"}

MAX_EDGE = 1568  # 長邊上限。更大不會提升辨識度，只是佔空間與 token。


def ext_for(media_type: str | None) -> str:
    if not media_type:
        return "bin"
    return EXT.get(media_type.lower().split(";")[0].strip(), "bin")


class Renderer:
    """把 anydoc 的 Document 序列化成 Markdown。

    不用 anydoc.to_markdown() 的兩個理由：
      1. 它的圖片只留 alt text，事後無法可靠對回 asset
      2. 它沒有投影片分隔，多頁 deck 會變成一坨無法定位的文字
    """

    def __init__(self, assets_dir: str | None, link_prefix: str, slide_marker: bool = True):
        self.assets_dir = assets_dir
        self.link_prefix = link_prefix.rstrip("/")
        self.slide_marker = slide_marker
        self.asset_paths: dict[int, str] = {}
        self.assets_written: list[dict] = []
        self.warnings: list[str] = []
        self._slide = 0

    # ---- assets ----

    def dump_assets(self, doc, shrink: bool = True) -> None:
        """寫出所有內嵌資源。anydoc 已依內容去重，同一張圖只有一個 asset。"""
        if self.assets_dir:
            os.makedirs(self.assets_dir, exist_ok=True)

        for a in doc.assets:
            data, media_type, size = (a.data, a.media_type, None)
            if shrink and media_type in MODEL_READABLE:
                data, media_type, size = self._shrink(a.data, a.media_type)

            name = f"{a.id}.{ext_for(media_type)}"
            rel = f"{self.link_prefix}/{name}" if self.link_prefix else name
            self.asset_paths[a.id] = rel

            if self.assets_dir:
                with open(os.path.join(self.assets_dir, name), "wb") as fh:
                    fh.write(data)

            self.assets_written.append(
                {
                    "asset_id": a.id,
                    "file": name,
                    "link": rel,
                    "media_type": media_type,
                    "bytes": len(data),
                    "pixels": list(size) if size else None,
                    "origin": a.origin_part,
                    "model_readable": media_type in MODEL_READABLE,
                }
            )
            if media_type not in MODEL_READABLE:
                self.warnings.append(
                    f"{name} 格式 {media_type} 多模態模型讀不了，已存檔但無法描述內容"
                )

    def _shrink(self, raw: bytes, media_type: str):
        try:
            from PIL import Image
        except ImportError:
            self.warnings.append("未安裝 Pillow，圖片未縮圖")
            return raw, media_type, None

        try:
            im = Image.open(io.BytesIO(raw))
        except Exception as exc:
            self.warnings.append(f"圖片無法解析，原樣保留：{exc}")
            return raw, media_type, None

        if max(im.size) <= MAX_EDGE:
            return raw, media_type, im.size

        im.thumbnail((MAX_EDGE, MAX_EDGE))
        buf = io.BytesIO()
        fmt = "PNG" if media_type == "image/png" else "JPEG"
        im.convert("RGB" if fmt == "JPEG" else im.mode).save(buf, fmt)
        return buf.getvalue(), f"image/{fmt.lower()}", im.size

    # ---- inline ----

    def _emphasis(self, text: str, style) -> str:
        if not text.strip() or style is None:
            return text
        # 屬性名未見於官方文件，用 getattr 保護：拿不到就不加強調，不會壞。
        if getattr(style, "code", False):
            return f"`{text}`"
        if getattr(style, "strikethrough", False):
            text = f"~~{text}~~"
        if getattr(style, "bold", False):
            text = f"**{text}**"
        if getattr(style, "italic", False):
            text = f"*{text}*"
        return text

    def inlines(self, content) -> str:
        out: list[str] = []
        link_url: str | None = None
        link_text: list[str] = []

        def flush() -> None:
            nonlocal link_url
            if link_url is not None:
                label = "".join(link_text) or link_url
                out.append(f"[{label}]({link_url})")
                link_url = None
                link_text.clear()

        for inl in content or []:
            kind = getattr(inl, "kind", None)

            if kind == "image":
                flush()
                src = getattr(inl, "source", None)
                alt = inl.alt or ""
                path = None
                if src is not None:
                    if getattr(src, "kind", None) == "asset":
                        path = self.asset_paths.get(src.asset_id)
                    elif getattr(src, "url", None):
                        path = src.url
                if path:
                    out.append(f"![{alt}]({path})")
                else:
                    self.warnings.append(f"image 無對應 asset，只保留 alt：{alt!r}")
                    out.append(alt)
                continue

            if getattr(inl, "note_id", None):
                flush()
                out.append(f"[^{inl.note_id}]")
                continue

            children = getattr(inl, "content", None) if kind == "link" else None
            text = self.inlines(children) if children else (inl.text or "")
            text = self._emphasis(text, getattr(inl, "style", None))
            target = getattr(inl, "target", None)
            # New AnyDoc versions expose LinkTarget(kind, value); older ones
            # used strings. Internal slide anchors have no Markdown target.
            url = getattr(target, "value", target)
            if getattr(target, "kind", None) == "anchor":
                url = None
            if isinstance(url, str) and url:
                if link_url != url:
                    flush()
                    link_url = url
                link_text.append(text)
                continue
            flush()
            out.append(text)

        flush()
        return "".join(out)

    # ---- blocks ----

    def render(self, blocks, depth: int = 0) -> list[str]:
        lines: list[str] = []

        for b in blocks or []:
            kind = getattr(b, "kind", None)

            if kind == "heading":
                level = b.level or 1
                # PPT 每頁標題是 level 2；拿它當投影片邊界
                if self.slide_marker and level == 2:
                    self._slide += 1
                    lines.append(f"<!-- Slide {self._slide} -->")
                lines += ["#" * min(level, 6) + " " + self.inlines(b.content), ""]

            elif kind == "paragraph":
                text = self.inlines(b.content)
                if text.strip():
                    lines += [text, ""]

            elif kind == "list":
                lines += self._render_list(b.list, depth)
                if depth == 0:
                    lines.append("")

            elif kind == "block_quote":
                inner = self.render(b.blocks, depth)
                while inner and not inner[-1].strip():
                    inner.pop()
                lines += [("> " + ln) if ln else ">" for ln in inner] + [""]

            elif kind == "table":
                lines += self._render_table(b.table)

            elif kind == "code":
                lines += [f"```{getattr(b, 'lang', None) or ''}", b.text or "", "```", ""]

            elif kind in ("thematic_break", "divider"):
                lines += ["---", ""]

            else:
                # 未知 kind：警告 + 盡量撈出內容。絕不靜默丟棄。
                self.warnings.append(f"未處理的 block kind: {kind!r}（已盡量保留內容）")
                if getattr(b, "content", None):
                    lines += [self.inlines(b.content), ""]
                if getattr(b, "blocks", None):
                    lines += self.render(b.blocks, depth)
                if getattr(b, "text", None):
                    lines += [b.text, ""]

        return lines

    def _render_list(self, lst, depth: int) -> list[str]:
        if lst is None:
            return []
        lines: list[str] = []
        ordered = str(getattr(lst, "marker", "")).lower() not in ("bullet", "none", "")
        start = getattr(lst, "start", 1) or 1
        pad = "  " * depth

        for i, item in enumerate(lst.items or []):
            checked = getattr(item, "checked", None)
            if checked is None:
                bullet = f"{start + i}." if ordered else "-"
            else:
                bullet = f"- [{'x' if checked else ' '}]"

            first, rest = "", []
            for j, ib in enumerate(item.blocks or []):
                if j == 0 and getattr(ib, "kind", None) == "paragraph":
                    first = self.inlines(ib.content)
                else:
                    rest += self.render([ib], depth + 1)

            lines.append(f"{pad}{bullet} {first}".rstrip())
            lines += [ln for ln in rest if ln != ""]

        return lines

    def _render_table(self, tbl) -> list[str]:
        if tbl is None or not getattr(tbl, "grid", None):
            return []

        rows: list[list[str]] = []
        for row in tbl.grid:
            cells: list[str] = []
            for slot in row:
                # 合併儲存格只有 origin 有內容。Markdown 無法表達合併，這裡是有損的。
                if getattr(slot, "kind", None) != "origin" or slot.cell is None:
                    cells.append("")
                    continue
                cell = slot.cell
                if (getattr(cell, "row_span", 1) or 1) > 1 or (getattr(cell, "col_span", 1) or 1) > 1:
                    self.warnings.append("表格有合併儲存格，Markdown 無法表達，已攤平")
                text = " ".join(ln for ln in self.render(cell.blocks) if ln.strip())
                cells.append(text.replace("|", "\\|").strip())
            rows.append(cells)

        if not rows:
            return []

        width = max(len(r) for r in rows)
        rows = [r + [""] * (width - len(r)) for r in rows]
        header_rows = getattr(tbl, "header_rows", 0) or 0

        lines: list[str] = []
        if header_rows:
            for r in rows[:header_rows]:
                lines.append("| " + " | ".join(r) + " |")
            lines.append("|" + "|".join([" --- "] * width) + "|")
            body = rows[header_rows:]
        else:
            # 無表頭要補一列空的，否則 Markdown 不會渲染成表格
            lines.append("|" + "|".join(["   "] * width) + "|")
            lines.append("|" + "|".join([" --- "] * width) + "|")
            body = rows
        for r in body:
            lines.append("| " + " | ".join(r) + " |")
        lines.append("")
        return lines

    def render_notes(self, doc) -> list[str]:
        notes = getattr(doc, "notes", None) or []
        if not notes:
            return []
        lines = ["", "---", ""]
        for n in notes:
            nid = getattr(n, "id", None)
            body = " ".join(ln for ln in self.render(getattr(n, "blocks", None)) if ln.strip())
            lines.append(f"[^{nid}]: {body}" if nid is not None else f"- {body}")
        return lines + [""]


IMAGE_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def shrink_image_file(source: str, destination: str) -> dict:
    """Copy a standalone image to destination, shrinking oversized ones.

    Slack screenshots arrive as plain image files rather than embedded assets,
    so they never pass through Renderer.dump_assets. Reuse the same long-edge
    budget here so a pasted screenshot costs the same as an embedded one.
    """
    media_type = IMAGE_MEDIA_TYPES.get(os.path.splitext(source)[1].lower())
    if media_type is None:
        raise SourceFormatError(f"unsupported image extension: {os.path.basename(source)}")

    with open(source, "rb") as fh:
        data = fh.read()

    warnings: list[str] = []
    renderer = Renderer(None, "")
    shrunk, media_type, size = renderer._shrink(data, media_type)
    warnings.extend(renderer.warnings)

    with open(destination, "wb") as fh:
        fh.write(shrunk)
    return {
        "media_type": media_type,
        "bytes": len(shrunk),
        "pixels": list(size) if size else None,
        "warnings": warnings,
    }


def convert(
    path: str,
    assets_dir: str | None = None,
    link_prefix: str = "assets",
    slide_marker: bool = True,
    shrink: bool = True,
) -> dict:
    import anydoc

    with open(path, "rb") as fh:
        data = fh.read()

    byte_format = anydoc.format_from_bytes(data)
    path_format = anydoc.format_from_path(path)
    if path_format in {"pdf", "pptx", "docx", "xlsx"} and byte_format != path_format:
        raise SourceFormatError(
            f"file content does not match .{path_format}: {os.path.basename(path)}"
        )
    if path_format == "csv":
        if b"\x00" in data:
            raise SourceFormatError(f"CSV contains binary NUL bytes: {os.path.basename(path)}")
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise SourceFormatError(
                f"CSV must be UTF-8: {os.path.basename(path)}"
            ) from exc
    detected_format = byte_format or path_format
    if detected_format == "pdf":
        try:
            md = anydoc.to_markdown_bytes(data, format="pdf").strip()
        except (anydoc.ConvertError, OSError) as exc:
            raise PdfTextExtractionError(str(exc) or type(exc).__name__) from exc
        if not md:
            raise PdfTextExtractionError("PDF 沒有可抽取的文字")
        md += "\n"
        return {
            "source": os.path.basename(path),
            "markdown": md,
            "chars": len(md),
            "assets": [],
            "warnings": [],
        }

    # Some text-oriented formats such as CSV cannot be reliably detected from
    # bytes alone. Pass the path-derived format explicitly after validation.
    doc = anydoc.to_document(data, format=detected_format)
    r = Renderer(assets_dir, link_prefix, slide_marker)
    r.dump_assets(doc, shrink=shrink)
    md = "\n".join(r.render(doc.blocks) + r.render_notes(doc))
    md = re.sub(r"\n{3,}", "\n\n", md).strip() + "\n"

    return {
        "source": os.path.basename(path),
        "markdown": md,
        "chars": len(md),
        "assets": r.assets_written,
        "warnings": list(dict.fromkeys(r.warnings)),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="doc2md",
        description="把 Office 與文字型 PDF 轉成 Markdown，Office 內嵌圖片存成獨立檔案。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("範例：", 1)[1] if "範例：" in __doc__ else None,
    )
    ap.add_argument("input", help="來源檔案")
    ap.add_argument("--assets-dir", help="圖片寫到這個目錄。不給則不寫檔，只在 markdown 留連結")
    ap.add_argument(
        "--link-prefix",
        default="assets",
        help="markdown 圖片連結的前綴，需為相對於 md 檔位置的路徑（預設 assets）",
    )
    ap.add_argument("--manifest", action="store_true", help="輸出 JSON 摘要而非 markdown")
    ap.add_argument("--no-slide-marker", action="store_true", help="不要插入投影片分隔註解")
    ap.add_argument("--no-shrink", action="store_true", help="不要縮圖")
    args = ap.parse_args(argv)

    if not os.path.isfile(args.input):
        print(f"找不到檔案：{args.input}", file=sys.stderr)
        return 2

    try:
        result = convert(
            args.input,
            assets_dir=args.assets_dir,
            link_prefix=args.link_prefix,
            slide_marker=not args.no_slide_marker,
            shrink=not args.no_shrink,
        )
    except ImportError:
        print(
            "缺少轉換依賴，請先執行 uv sync --project operations/app --extra dev --extra docs",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:
        msg = str(exc)
        print(f"轉換失敗：{type(exc).__name__}: {msg}", file=sys.stderr)
        if "unsupported" in msg.lower() or "image" in msg.lower():
            print("若是掃描或純圖片 PDF，請直接把檔案交給多模態模型讀，不要走這支程式。", file=sys.stderr)
        return 1

    if args.manifest:
        print(json.dumps({k: v for k, v in result.items() if k != "markdown"},
                         ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(result["markdown"])

    for w in result["warnings"]:
        print(f"warning: {w}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
