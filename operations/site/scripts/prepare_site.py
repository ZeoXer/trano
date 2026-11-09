#!/usr/bin/env python3
"""Prepare a safe, generated MkDocs source tree from the journal."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import shutil
from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

import yaml
from markdown import markdown as render_markdown


HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>\n]*>|<![A-Za-z][^>\n]*>")
SUMMARY_RE = re.compile(r"^## 摘要\s+(.*?)(?=^##\s|\Z)", re.MULTILINE | re.DOTALL)
OPERATIONS_ROOT = Path(__file__).resolve().parents[2]
CATEGORIES_FILE = OPERATIONS_ROOT / "config" / "categories.json"
MANAGEMENT_FILE = OPERATIONS_ROOT / "config" / "site_management.json"
TRUSTED_PAGES_ROOT = OPERATIONS_ROOT / "site" / "pages"
MKDOCS_FILE = OPERATIONS_ROOT / "site" / "mkdocs.yml"
SITE_URL_RE = re.compile(r"^site_url:\s*[\"']?([^\"'\s]+)[\"']?\s*$", re.MULTILINE)
CALLBACK_PAGE = Path("manage") / "callback" / "index.html"
GITLAB_ORIGIN_PLACEHOLDER = "{{GITLAB_ORIGIN}}"
REQUIRED_METADATA = ("title", "date", "category", "tags", "job_id")
LIFECYCLE_STATUSES = frozenset({"active", "archived"})
JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
ALLOWED_ORIGINAL_EXTENSIONS = {
    ".pdf", ".pptx", ".docx", ".xlsx", ".csv",
    ".png", ".jpg", ".jpeg", ".gif", ".webp",
}
MAX_ORIGINAL_BYTES = 20 * 1024 * 1024
MAX_BUNDLE_ORIGINAL_BYTES = 100 * 1024 * 1024
GENERATED_SENTINEL = ".operations-journal-generated"
# Publication times are shown in one fixed zone; the header states it once for every page.
DISPLAY_TIMEZONE = ZoneInfo("Asia/Taipei")
IMAGE_LINK_RE = re.compile(r"!\[[^\]]*\]\(\s*<?([^)>\s]+)>?(?:\s+[^)]*)?\)")
FENCED_CODE_RE = re.compile(r"(?:```|~~~).*?(?:```|~~~)", re.DOTALL)
SAFE_LINK_SCHEMES = frozenset({"http", "https", "mailto"})
# Fenced blocks, inline code spans, and URL autolinks keep their literal '<'.
# The renderer escapes code content itself; escaping it here would display '&lt;'.
CODE_REGION_RE = re.compile(
    r"^[ \t]*(?P<fence>`{3,}|~{3,})[^\n]*\n.*?^[ \t]*(?P=fence)[`~]*[ \t]*$"
    r"|(?P<ticks>`+)(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)(?P=ticks)(?!`)"
    r"|<(?:https?://|mailto:)[^\s<>]+>",
    re.MULTILINE | re.DOTALL,
)
# Keep in sync with markdown_extensions in operations/site/mkdocs.yml.
RENDER_EXTENSIONS = (
    "admonition", "attr_list", "def_list", "footnotes", "tables", "toc",
    "pymdownx.details", "pymdownx.superfences", "pymdownx.tasklist",
)
TABLE_ALIGN_STYLE_RE = re.compile(r"text-align:\s*(?:left|center|right);?")
UNSAFE_RENDERED_TAGS = frozenset({
    "script", "style", "iframe", "frame", "frameset", "object", "embed", "applet",
    "form", "button", "textarea", "select", "link", "meta", "base", "svg", "math",
    "template", "noscript",
})


@dataclass(frozen=True)
class Document:
    title: str
    job_id: str
    published: date
    category: str
    category_label: str
    tags: tuple[str, ...]
    relative_path: Path
    summary: str
    source_date: str | None
    content_notice: str | None
    lifecycle_status: str
    archived_at: str | None
    archived_by: str | None
    archive_reason: str | None
    publication: Publication | None = None
    search_excluded: bool = False
    has_fulltext: bool = False
    source_format: str = "未知"
    reading_mode: str = "summary"
    source_name: str = "來源資訊未提供"
    source_url: str | None = None
    source_details: tuple[str, ...] = ()
    original_links: tuple[tuple[str, str], ...] = ()

    @property
    def entry_link(self) -> str:
        return self.link

    @property
    def link(self) -> str:
        if self.relative_path.name == "index.md":
            public_path = self.relative_path.parent.as_posix() + "/"
        else:
            public_path = self.relative_path.with_suffix("").as_posix() + "/"
        return quote(public_path, safe="/")

    @property
    def is_active(self) -> bool:
        return self.lifecycle_status == "active"

    @property
    def publication_time(self) -> datetime | None:
        if self.publication is None:
            return None
        return self.publication.merged_at.astimezone(DISPLAY_TIMEZONE)

    @property
    def publication_label(self) -> str:
        local_time = self.publication_time
        if local_time is None:
            return "合併時間未取得"
        return f"{local_time:%Y-%m-%d %H:%M:%S}"

    @property
    def publication_month(self) -> str:
        return self.publication_time.strftime("%Y-%m") if self.publication_time else "合併時間未取得"


@dataclass(frozen=True)
class Publication:
    name: str
    merged_at: datetime


def load_publications(path: Path | None) -> dict[str, Publication]:
    if path is None:
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Publication data must be an object")
    publications = {}
    for job_id, row in raw.items():
        if not JOB_ID_RE.fullmatch(job_id) or not isinstance(row, dict):
            raise ValueError("Invalid publication record")
        if not all(isinstance(row.get(key), str) and row[key].strip() for key in ("name", "merged_at")):
            raise ValueError("Publication record has missing fields")
        merged_at = datetime.fromisoformat(row["merged_at"].replace("Z", "+00:00"))
        if merged_at.tzinfo is None:
            raise ValueError("Publication time must include timezone")
        publications[job_id] = Publication(row["name"], merged_at)
    return publications


def publication_person(document: Document) -> str:
    return document.publication.name if document.publication else "發布者未取得"


def load_categories(path: Path = CATEGORIES_FILE) -> dict[str, dict[str, str]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{path}: categories must be a non-empty list")
    categories: dict[str, dict[str, str]] = {}
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError(f"{path}: category entries must be objects")
        value = str(item.get("value", "")).strip()
        label = str(item.get("label", "")).strip()
        description = str(item.get("description", "")).strip()
        if not value or not label or not description or value in categories:
            raise ValueError(f"{path}: invalid or duplicate category: {value!r}")
        categories[value] = {"label": label, "description": description}
    return categories


def load_site_url(path: Path = MKDOCS_FILE) -> str:
    match = SITE_URL_RE.search(path.read_text(encoding="utf-8"))
    if not match:
        raise ValueError(f"{path}: missing site_url")
    site_url = match.group(1)
    if urlsplit(site_url).scheme != "https" or not site_url.endswith("/"):
        raise ValueError(f"{path}: site_url must be an https URL ending with '/'")
    return site_url


def load_management_config(
    path: Path = MANAGEMENT_FILE, mkdocs_file: Path = MKDOCS_FILE
) -> dict[str, object]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: management config must be an object")
    required = (
        "gitlab_base_url", "project_id", "project_path", "target_branch",
        "journal_root", "branch_prefix", "oauth_callback_path", "oauth_scope",
        "minimum_access_level",
    )
    missing = [key for key in required if key not in raw]
    if missing:
        raise ValueError(f"{path}: missing fields: {', '.join(missing)}")
    oauth_client_id = str(raw.get("oauth_client_id", "")).strip()
    raw["enabled"] = bool(raw.get("enabled")) and bool(oauth_client_id)
    raw["oauth_client_id"] = oauth_client_id
    if raw["oauth_scope"] != "api":
        raise ValueError(f"{path}: oauth_scope must be api")
    levels = raw["minimum_access_level"]
    if not isinstance(levels, dict) or levels.get("archive") != 30 or levels.get("delete") != 40:
        raise ValueError(f"{path}: expected archive=30 and delete=40 access levels")
    if urlsplit(str(raw["gitlab_base_url"])).scheme != "https":
        raise ValueError(f"{path}: gitlab_base_url must use https")
    # The redirect URI is fixed at build time so a page opened over plain http
    # can never send an http callback URL to GitLab.
    raw["site_url"] = load_site_url(mkdocs_file)
    raw["oauth_redirect_uri"] = urljoin(raw["site_url"], str(raw["oauth_callback_path"]).lstrip("/"))
    return raw


def split_front_matter(markdown: str, source: Path) -> tuple[str, dict[str, object], str]:
    lines = markdown.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise ValueError(f"{source}: missing YAML front matter")

    closing = next((index for index, line in enumerate(lines[1:], start=1) if line.strip() == "---"), None)
    if closing is None:
        raise ValueError(f"{source}: unterminated YAML front matter")

    header = "".join(lines[: closing + 1])
    body = "".join(lines[closing + 1 :])
    metadata = yaml.safe_load("".join(lines[1:closing])) or {}
    if not isinstance(metadata, dict):
        raise ValueError(f"{source}: YAML front matter must be an object")
    return header, metadata, body


def sanitize_markdown(markdown: str) -> str:
    """Remove comments and escape raw HTML so uploaded documents cannot inject scripts."""
    without_comments = HTML_COMMENT_RE.sub("", markdown)
    parts: list[str] = []
    last = 0
    for match in CODE_REGION_RE.finditer(without_comments):
        parts.append(_escape_html(without_comments[last:match.start()]))
        parts.append(match.group(0))
        last = match.end()
    parts.append(_escape_html(without_comments[last:]))
    safe_markdown = "".join(parts)
    validate_rendered_markdown(safe_markdown)
    return safe_markdown


def _escape_html(text: str) -> str:
    escaped_tags = HTML_TAG_RE.sub(lambda match: html.escape(match.group(0)), text)
    # Escaping every remaining '<' also covers multiline or malformed HTML tags,
    # which a tag-shaped regular expression cannot parse safely.
    return escaped_tags.replace("<", "&lt;")


def validate_rendered_markdown(markdown: str) -> None:
    """Render with the site's extensions and reject executable HTML output."""
    rendered = render_markdown(markdown, extensions=list(RENDER_EXTENSIONS))
    validator = _RenderedMarkdownValidator()
    validator.feed(rendered)
    validator.close()


class _RenderedMarkdownValidator(HTMLParser):
    """Validate only renderer-produced HTML; raw source HTML is escaped first."""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._validate_tag(tag)
        self._validate_attributes(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._validate_tag(tag)
        self._validate_attributes(tag, attrs)

    @staticmethod
    def _validate_tag(tag: str) -> None:
        # Defense in depth: a code region detected differently from the renderer
        # must still not be able to emit executable elements.
        if tag.casefold() in UNSAFE_RENDERED_TAGS:
            raise ValueError(f"unsafe Markdown-generated element: {tag}")

    @staticmethod
    def _validate_attributes(tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for raw_name, value in attrs:
            name = raw_name.casefold()
            # The tables extension renders column alignment as an inline style.
            if name == "style" and tag.casefold() in {"th", "td"} and TABLE_ALIGN_STYLE_RE.fullmatch(value or ""):
                continue
            if name.startswith("on") or name in {"style", "srcdoc", "formaction"}:
                raise ValueError(f"unsafe Markdown-generated attribute: {name}")
            if name not in {"href", "src"} or value is None:
                continue
            compact = re.sub(r"[\x00-\x20\x7f]+", "", html.unescape(value).strip())
            scheme = urlsplit(compact).scheme.casefold()
            if scheme and scheme not in SAFE_LINK_SCHEMES:
                raise ValueError(f"unsafe Markdown link scheme: {scheme}")


def safe_source_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username:
        return None
    return value


def reading_metadata(bundle: Path, metadata: dict, content: dict) -> dict:
    """Use optional bundle metadata without exposing it verbatim to the theme."""
    path = bundle / "metadata.json"
    raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    source = raw.get("source", {})
    files = source.get("files", [])
    formats = {Path(str(item.get("name") or item.get("repository_path", ""))).suffix.lower() for item in files}
    labels = {".pptx": "PPT", ".ppt": "PPT", ".pdf": "PDF", ".md": "Markdown", ".docx": "Word", ".xlsx": "Excel", ".csv": "CSV"}
    detected = {labels.get(ext, "其他") for ext in formats}
    source_format = str(content.get("source_format") or "auto")
    if source_format == "auto":
        source_format = next(iter(detected)) if len(detected) == 1 else "混合來源" if detected else "Slack 討論" if source.get("type") == "slack_thread" else "未知"
    mode = str(content.get("reading_mode") or "auto")
    if mode not in {"auto", "summary", "fulltext", "note"}:
        raise ValueError(f"{bundle}: unsupported reading_mode: {mode}")
    # All documents open the organized summary, including legacy fulltext/note metadata.
    mode = "summary"
    url = safe_source_url(content.get("source_url")) or safe_source_url(source.get("reference")) or safe_source_url(metadata.get("source"))
    names = [str(item.get("name") or Path(str(item.get("repository_path", ""))).name) for item in files]
    name = str(content.get("source_name") or "、".join(filter(None, names)) or (urlsplit(url).hostname if url else "來源資訊未提供"))
    details = []
    for label, value in (("作者", content.get("author")), ("擷取時間", source.get("snapshot_at")), ("整理版本", raw.get("agent", {}).get("prompt_version"))):
        if value:
            details.append(f"{label}：{value}")
    warnings = [str(item) for item in raw.get("output", {}).get("warnings", [])]
    notices = [str(content["notice"])] if content.get("notice") else []
    notices.extend(warnings)
    links = []
    for item in files:
        original = bundle / "originals" / Path(str(item.get("repository_path", ""))).name
        if original.is_file():
            links.append((str(item.get("name") or original.name), "originals/" + quote(original.name, safe="")))
    return dict(has_fulltext=(bundle / "source.md").is_file(), source_format=source_format,
                reading_mode=mode, source_name=name, source_url=url, source_details=tuple(details),
                original_links=tuple(links), content_notice="；".join(dict.fromkeys(notices)) or None)


def reading_body(body: str, document: Document) -> str:
    """Fold source notes and omit only the legacy, generated source footer.

    Keep the stored journal untouched, including its original download links.
    Custom source sections and headings inside code blocks remain visible.
    """
    masked = CODE_REGION_RE.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)), body)
    headings = list(re.finditer(r"^## ([^\n]+)[ \t]*$", masked, re.MULTILINE))
    footer = (
        '!!! info "原始資料"\n'
        '    以下為本篇整理的來源。轉換原文保存完整的來源文字、投影片內容與 Slack 對話，可用於核對上方整理結果。\n\n'
        '    [查看完整轉換原文 →](source.md){ .md-button }'
    )
    for index in range(len(headings) - 1, -1, -1):
        heading = headings[index]
        end = headings[index + 1].start() if index + 1 < len(headings) else len(body)
        section = body[heading.end():end].strip()
        title = heading.group(1).strip()
        remove = title in {"來源備註", "轉換警告"} and bool(document.content_notice)
        if title == "來源" and document.has_fulltext and section.startswith(footer):
            remainder = section[len(footer):].strip()
            # Strip the footer only when every attachment link is available above.
            if remainder.startswith("### 原始附件"):
                remainder = remainder[len("### 原始附件"):].strip()
            attachment_lines = remainder.splitlines() if remainder else []
            remove = all(
                not line.strip() or (
                    re.fullmatch(r"- \[.*\]\(originals/[^)]+\)\{ download \} — [\d,]+ bytes", line)
                    and any(f"]({unquote(link)})" in line for _, link in document.original_links)
                ) for line in attachment_lines
            )
        if remove:
            body = body[:heading.start()] + body[end:]
    return body


def parse_document(
    source_file: Path,
    journal_root: Path,
    categories: dict[str, dict[str, str]],
    management: dict[str, object],
    publications: dict[str, Publication] | None = None,
) -> tuple[Document, str]:
    raw = source_file.read_text(encoding="utf-8")
    _, metadata, body = split_front_matter(raw, source_file)
    missing = [key for key in REQUIRED_METADATA if key not in metadata]
    if missing:
        raise ValueError(f"{source_file}: missing front matter fields: {', '.join(missing)}")

    title = str(metadata["title"]).strip()
    job_id = str(metadata["job_id"]).strip()
    category = str(metadata["category"]).strip()
    raw_tags = metadata["tags"]
    if not title or not category:
        raise ValueError(f"{source_file}: title and category cannot be empty")
    if not JOB_ID_RE.fullmatch(job_id):
        raise ValueError(f"{source_file}: job_id must be 32 lowercase hexadecimal characters")
    if category not in categories:
        raise ValueError(f"{source_file}: unknown category: {category}")
    if not isinstance(raw_tags, list) or not all(isinstance(tag, str) and tag.strip() for tag in raw_tags):
        raise ValueError(f"{source_file}: tags must be a list of non-empty strings")

    raw_date = metadata["date"]
    if isinstance(raw_date, datetime):
        published = raw_date.date()
    elif isinstance(raw_date, date):
        published = raw_date
    else:
        try:
            published = date.fromisoformat(str(raw_date))
        except ValueError as error:
            raise ValueError(f"{source_file}: date must use YYYY-MM-DD") from error

    summary_match = SUMMARY_RE.search(body)
    summary = ""
    if summary_match:
        summary = IMAGE_LINK_RE.sub("", summary_match.group(1))
        summary = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", summary)
        summary = re.sub(r"\s+", " ", summary).strip()

    content = metadata.get("content") or {}
    lifecycle = metadata.get("lifecycle") or {}
    if not isinstance(content, dict) or not isinstance(lifecycle, dict):
        raise ValueError(f"{source_file}: content and lifecycle must be objects")
    lifecycle_status = str(lifecycle.get("status", "active")).strip()
    if lifecycle_status not in LIFECYCLE_STATUSES:
        raise ValueError(f"{source_file}: unsupported lifecycle status: {lifecycle_status}")
    source_date = _optional_text(content.get("source_date"))
    # Existing bundles may keep extraction limitations only in the organized body.
    limitations = re.findall(r"^## (?:來源備註|轉換警告)\s+(.*?)(?=^##\s|\Z)", body, re.MULTILINE | re.DOTALL)
    if limitations:
        content = {**content, "notice": "；".join(filter(None, [str(content.get("notice") or ""), *(re.sub(r"\s+", " ", item).strip() for item in limitations)]))}

    document = Document(
        title=title,
        job_id=job_id,
        published=published,
        category=category,
        category_label=categories[category]["label"],
        tags=tuple(tag.strip() for tag in raw_tags),
        relative_path=source_file.relative_to(journal_root),
        summary=summary,
        source_date=source_date,
        lifecycle_status=lifecycle_status,
        archived_at=_optional_text(lifecycle.get("archived_at")),
        archived_by=_optional_text(lifecycle.get("archived_by")),
        archive_reason=_optional_text(lifecycle.get("reason")),
        publication=(publications or {}).get(job_id),
        search_excluded=isinstance(metadata.get("search"), dict) and metadata["search"].get("exclude") is True,
        **reading_metadata(source_file.parent, metadata, content),
    )
    safe_header = _public_front_matter(metadata, source_file, exclude_from_search=not document.is_active)
    safe_body = sanitize_markdown(reading_body(body, document))
    return document, safe_header + _document_header(document, management) + safe_body + _document_actions(document, management)


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _public_front_matter(
    metadata: dict[str, object], source_file: Path, *, exclude_from_search: bool
) -> str:
    """Pass MkDocs only the front matter the site needs.

    The theme renders front matter without HTML escaping, and keys such as
    template, description, or location change the generated page, so document
    front matter never reaches MkDocs as-is.
    """
    title = str(metadata.get("title", "")).strip()
    if not title:
        raise ValueError(f"{source_file}: title cannot be empty")
    search = metadata.get("search") or {}
    if not isinstance(search, dict):
        raise ValueError(f"{source_file}: search must be an object")
    public: dict[str, object] = {"title": html.escape(title)}
    if exclude_from_search or search.get("exclude") is True:
        public["search"] = {"exclude": True}
    return _front_matter(public)


def _front_matter(metadata: dict[str, object]) -> str:
    dumped = yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{dumped}\n---\n"


def _document_header(document: Document, management: dict[str, object], *, fulltext: bool = False) -> str:
    values = [
        (f"合併時間（{display_timezone_label()}）", document.publication_label),
        ("發布者", publication_person(document)),
    ]
    facts = "".join(
        f'<div><dt>{html.escape(label)}</dt><dd>{html.escape(value)}</dd></div>'
        for label, value in values
    )
    lifecycle = ""
    if not document.is_active:
        details = " · ".join(
            value for value in (
                f"由 {document.archived_by} 封存" if document.archived_by else None,
                document.archived_at,
                document.archive_reason,
            ) if value
        )
        lifecycle = (
            '<aside class="knowledge-lifecycle knowledge-lifecycle--archived">'
            '<strong>此文件已封存</strong>'
            f'<span>{html.escape(details or "不再出現在一般索引與搜尋結果中。")}</span>'
            "</aside>"
        )
    notice = ""
    if document.content_notice:
        notice = (
            '<aside class="knowledge-validity">'
            '<strong>內容提醒</strong>'
            f'<span>{html.escape(document.content_notice)}</span>'
            "</aside>"
        )
    base = "../" if fulltext else ""
    tabs = ""
    if document.has_fulltext:
        tabs = '<nav class="knowledge-reading" aria-label="閱讀版本">' + "".join(
            f'<a href="{href}"' + (' aria-current="page"' if active else '') + f'>{label}</a>'
            for href, label, active in (("../" if fulltext else "./", "重點整理", not fulltext),
                                       ("./" if fulltext else "source/", "閱讀全文", fulltext))
        ) + '</nav>'
    links = []
    links.extend(f'<a href="{base}{html.escape(link, quote=True)}">原始附件：{html.escape(name)}</a>' for name, link in document.original_links)
    source_details = '<details class="knowledge-source-details"><summary>來源資訊</summary><ul>' + "".join(
        f'<li>{html.escape(item)}</li>' for item in (
            f"來源：{document.source_name}",
            f"內容用途：{document.category_label} · {document.source_format}",
            *([f"來源日期：{document.source_date}"] if document.source_date else []),
            *document.source_details,
        )
    ) + '<li>閱讀全文提供轉換後的文字與圖片；原始附件請使用附件入口。</li></ul>' + notice + '</details>'
    return (
        f"# {markdown_text(document.title)}{' · 轉換全文' if fulltext else ''}\n\n"
        + tabs + lifecycle
        + '<dl class="knowledge-document-facts">' + facts + '</dl>'
        + '<div class="knowledge-source-links">' + "".join(links) + '</div>'
        + source_details + ('<p class="knowledge-version-label">轉換全文</p>' if fulltext else '') + "\n\n"
    )



def _document_actions(document: Document, management: dict[str, object]) -> str:
    project_url = (
        str(management["gitlab_base_url"]).rstrip("/")
        + "/"
        + str(management["project_path"]).strip("/")
    )
    issue_query = urlencode({
        "issue[title]": f"Trano 回饋：{document.title}",
        "issue[description]": (
            f"文件：{document.title}\n"
            f"Job ID：{document.job_id}\n"
            f"頁面：{{{{PAGE_URL}}}}\n\n"
            "問題或建議：\n"
        ),
    })
    feedback_url = html.escape(f"{project_url}/-/issues/new?{issue_query}", quote=True)
    controls = ""
    if bool(management.get("enabled")):
        archive_button = "" if not document.is_active else (
            '<button type="button" class="knowledge-manage-button" data-journal-action="archive" '
            'data-help="建立封存 MR；文件仍可由直接連結查看">封存文件</button>'
        )
        controls = (
            archive_button
            + '<button type="button" class="knowledge-manage-button knowledge-manage-button--danger" '
            'data-journal-action="delete" data-help="建立刪除 MR；移除完整文件 bundle">刪除文件</button>'
        )
    return (
        '\n<section class="knowledge-document-actions" data-journal-document '
        f'data-job-id="{html.escape(document.job_id, quote=True)}" '
        f'data-document-title="{html.escape(document.title, quote=True)}" '
        f'data-lifecycle-status="{html.escape(document.lifecycle_status, quote=True)}">'
        '<span>內容有誤或不再適用？</span>'
        f'<a href="{feedback_url}" data-journal-feedback>回報問題</a>'
        f'{controls}</section>\n'
    )


def prepare_auxiliary_page(source_file: Path, document: Document, management: dict[str, object], *, search_excluded: bool = False) -> str:
    raw = source_file.read_text(encoding="utf-8")
    _, metadata, body = split_front_matter(raw, source_file)
    # Legacy source pages explicitly excluded themselves; parent policy now owns search visibility.
    metadata.pop("search", None)
    metadata["title"] = "轉換全文：" + document.title
    body = re.sub(r"^\[← 返回整理版\].*\n", "", body, count=1, flags=re.MULTILINE)
    # Older bundles embed this template note; the shared source details already
    # explain the conversion. Leave any custom notes in the source untouched.
    body = re.sub(
        r'\A\s*!!! note "來源說明"\n'
        r'    本頁保存轉換後的文字與可讀圖片，供核對整理結果使用；'
        r'原始附件可從(?:整理版的「來源」區塊|本頁頂部|頁面頂部)下載。\s*',
        '', body, count=1,
    )
    # A converted bundle may contain several H1s; keep all sections in Material's TOC.
    parts, last = [], 0
    for match in CODE_REGION_RE.finditer(body):
        parts.extend([re.sub(r"^# ", "## ", body[last:match.start()], flags=re.MULTILINE), match.group(0)])
        last = match.end()
    parts.append(re.sub(r"^# ", "## ", body[last:], flags=re.MULTILINE))
    body = "".join(parts)
    return (_public_front_matter(metadata, source_file, exclude_from_search=not document.is_active or search_excluded)
            + _document_header(document, management, fulltext=True) + sanitize_markdown(body))


def markdown_text(value: str) -> str:
    escaped = html.escape(value.replace("\n", " "), quote=False)
    return re.sub(r"([\\`*_{}\[\]()#+.!|\-])", r"\\\1", escaped)


def document_line(document: Document, *, prefix: str = "") -> str:
    tags = " ".join(f"`#{markdown_text(tag)}`" for tag in document.tags[:3])
    link = prefix + document.entry_link
    return (
        f"- **[{markdown_text(document.title)}]({link})** — 合併時間：{markdown_text(document.publication_label)}"
        f" · `{markdown_text(document.category_label)}` {tags}"
        f" · 發布者：{markdown_text(publication_person(document))}"
    )


def document_card(document: Document, *, prefix: str = "") -> str:
    link = html.escape(prefix + document.entry_link, quote=True)
    title = html.escape(document.title)
    category = html.escape(document.category_label)
    summary = html.escape(document.summary or "開啟文件查看完整內容。")
    return (
        f'<a class="knowledge-card" href="{link}">'
        '<span class="knowledge-card__meta">'
        f'<span>合併時間：{html.escape(document.publication_label)}</span></span>'
        f'<span class="knowledge-card__publisher">發布者：{html.escape(publication_person(document))}</span>'
        f'<strong class="knowledge-card__title">{title}</strong>'
        f'<span class="knowledge-card__summary">{summary}</span>'
        f'<span class="knowledge-card__category">{category}</span>'
        "</a>"
    )


def content_list(documents: list[Document], *, prefix: str = "") -> list[str]:
    if not documents:
        return ['<p class="knowledge-lead">目前尚無內容。</p>']
    rows = []
    for document in documents:
        link = html.escape(prefix + document.entry_link, quote=True)
        rows.append(
            '<li class="knowledge-list__item">'
            f'<a class="knowledge-list__title" href="{link}">{html.escape(document.title)}</a>'
            f'<p class="knowledge-list__meta">{html.escape(document.category_label)} · {html.escape(document.source_format)}</p>'
            f'<p class="knowledge-list__summary">{html.escape((document.summary[:140] + "…" if len(document.summary) > 140 else document.summary) or "開啟內容閱讀。")}</p>'
            f'<p class="knowledge-list__publication">合併時間：{html.escape(document.publication_label)} · 發布者：{html.escape(publication_person(document))}</p>'
            '</li>'
        )
    return ['<ul class="knowledge-list">', *rows, '</ul>']


def card_grid(documents: list[Document], *, prefix: str = "") -> list[str]:
    if not documents:
        return ['<p class="knowledge-lead">目前尚無內容。</p>']
    return ['<div class="knowledge-grid">', *(document_card(item, prefix=prefix) for item in documents), "</div>"]


def category_anchor(category: str) -> str:
    """Build the fragment MkDocs uses for the category heading."""
    slug = re.sub(r"[^\w\- ]", "", category.casefold(), flags=re.UNICODE)
    return quote(re.sub(r"[\s\-]+", "-", slug).strip("-"))


def category_grid(documents: list[Document]) -> list[str]:
    counts: dict[str, int] = {}
    for document in documents:
        counts[document.category] = counts.get(document.category, 0) + 1

    cards = []
    for category, count in sorted(counts.items(), key=lambda item: item[0].casefold()):
        label = html.escape(documents_by_category_label(documents, category))
        noun = "篇文件"
        cards.append(
            f'<a class="knowledge-category" href="categories/#{category_anchor(category)}">'
            f'<span class="knowledge-category__icon" aria-hidden="true">{html.escape(category[:1].upper())}</span>'
            f'<span><strong>{label}</strong><small>{count} {noun}</small></span>'
            '<span class="knowledge-category__arrow" aria-hidden="true">→</span>'
            "</a>"
        )
    return ['<div class="knowledge-categories">', *cards, "</div>"]


def documents_by_category_label(documents: list[Document], category: str) -> str:
    return next(document.category_label for document in documents if document.category == category)


def generated_page(
    title: str,
    lines: list[str],
    *,
    show_heading: bool = True,
    search_exclude: bool = True,
) -> str:
    content = ["---", f'title: "{title}"']
    if search_exclude:
        content.extend(["search:", "  exclude: true"])
    content.extend(["---", ""])
    if show_heading:
        content.extend([f"# {title}", ""])
    content.extend(lines)
    return "\n".join(content).rstrip() + "\n"


def write_indexes(output_root: Path, documents: list[Document]) -> None:
    active = [document for document in documents if document.is_active]
    latest = sorted(active, key=lambda item: (
        item.publication.merged_at.timestamp() if item.publication else float("-inf"), item.title,
    ), reverse=True)

    home_lines = [
        '<section class="knowledge-hero">',
        '<h1 class="knowledge-home-title">Trano</h1>',
        '<p>查找操作步驟、技術筆記與決策紀錄。</p>',
        '<a class="knowledge-search" href="?q=" data-knowledge-search><span aria-hidden="true">⌕</span><span>搜尋內容、操作步驟、專有名詞……</span><kbd>搜尋</kbd></a>',
        "</section>",
        '<section class="knowledge-latest" aria-label="最新內容">',
        '<div class="knowledge-section-heading knowledge-section-heading--compact"><h2>最新內容</h2><a href="documents/">所有內容 →</a></div>',
        *card_grid(latest[:6]),
        "</section>",
        '<div class="knowledge-section-heading"><h2>依用途瀏覽</h2><a href="categories/">所有分類 →</a></div>',
        *category_grid(active),
        f'<p class="knowledge-count">共收錄 {len(active)} 篇內容</p>',
        '<section class="knowledge-contribute"><div><span class="knowledge-eyebrow">CONTRIBUTE</span><h2>如何使用 Trano</h2><p>從 Slack 把討論存成文件、回報錯誤，或封存不再適用的內容。</p></div><a class="knowledge-button knowledge-button--secondary" href="contribute/">查看使用教學 →</a></section>',
    ]
    (output_root / "index.md").write_text(
        generated_page("首頁", home_lines, show_heading=False), encoding="utf-8"
    )

    all_documents = [
        '<p class="knowledge-lead">依合併時間排列；可搜尋整理內容與轉換全文。</p>',
        *card_grid(latest, prefix="../"),
    ]
    documents_index = output_root / "documents" / "index.md"
    documents_index.parent.mkdir(parents=True, exist_ok=True)
    documents_index.write_text(generated_page("所有內容", all_documents), encoding="utf-8")

    archive_lines: list[str] = []
    months = sorted({document.publication_month for document in active if document.publication}, reverse=True)
    if any(document.publication is None for document in active):
        months.append("合併時間未取得")
    for month in months:
        archive_lines.extend([f"## {month}", ""])
        archive_lines.extend(card_grid(
            [document for document in latest if document.publication_month == month], prefix="../"
        ))
        archive_lines.append("")
    archive = output_root / "archive" / "index.md"
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_text(generated_page("年月索引", archive_lines), encoding="utf-8")

    category_lines: list[str] = []
    for category in sorted({document.category for document in active}, key=str.casefold):
        label = documents_by_category_label(active, category)
        category_lines.extend([f"## {markdown_text(label)}", ""])
        category_lines.extend(card_grid(
            [document for document in latest if document.category == category], prefix="../"
        ))
        category_lines.append("")
    categories = output_root / "categories" / "index.md"
    categories.parent.mkdir(parents=True, exist_ok=True)
    categories.write_text(generated_page("分類", category_lines), encoding="utf-8")

    tag_lines: list[str] = []
    for tag in sorted({tag for document in active for tag in document.tags}, key=str.casefold):
        tag_lines.extend([f"## #{markdown_text(tag)}", ""])
        tag_lines.extend(card_grid(
            [document for document in latest if tag in document.tags], prefix="../"
        ))
        tag_lines.append("")
    tags = output_root / "tags" / "index.md"
    tags.parent.mkdir(parents=True, exist_ok=True)
    tags.write_text(generated_page("標籤", tag_lines), encoding="utf-8")


def prepare_site(
    journal_root: Path, output_root: Path, site_assets: Path,
    publication_file: Path | None = None,
) -> list[Document]:
    journal_root = journal_root.resolve()
    output_root = output_root.resolve()
    site_assets = site_assets.resolve()
    if (
        output_root == journal_root
        or output_root == Path(output_root.anchor)
        or output_root in journal_root.parents
        or journal_root in output_root.parents
    ):
        raise ValueError("unsafe output directory")

    document_root = journal_root / "documents"
    if not document_root.is_dir():
        raise ValueError(f"missing documents directory under: {journal_root}")

    reset_generated_output(output_root)
    categories = load_categories()
    management = load_management_config()
    publications = load_publications(publication_file)

    source_files = list(document_root.rglob("index.md"))

    documents: list[Document] = []
    for source_file in sorted(source_files):
        document, safe_markdown = parse_document(
            source_file, journal_root, categories, management, publications
        )
        destination = output_root / document.relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(safe_markdown, encoding="utf-8")
        auxiliary_source = source_file.parent / "source.md"
        if auxiliary_source.is_file():
            auxiliary_destination = destination.with_name(auxiliary_source.name)
            auxiliary_destination.write_text(
                prepare_auxiliary_page(auxiliary_source, document, management, search_excluded=document.search_excluded), encoding="utf-8"
            )
        bundled_assets = source_file.parent / "assets"
        if bundled_assets.is_dir():
            shutil.copytree(bundled_assets, destination.parent / "assets")
        bundled_originals = source_file.parent / "originals"
        if bundled_originals.is_dir():
            validate_bundle_originals(source_file.parent, journal_root)
            shutil.copytree(bundled_originals, destination.parent / "originals")
        documents.append(document)

    for asset_directory in ("stylesheets", "javascripts", "images"):
        source = site_assets / asset_directory
        if source.is_dir():
            shutil.copytree(source, output_root / asset_directory)
    if TRUSTED_PAGES_ROOT.is_dir():
        shutil.copytree(TRUSTED_PAGES_ROOT, output_root, dirs_exist_ok=True)
    write_public_management_config(output_root, management)
    write_display_config(output_root)
    render_callback_page(output_root, management)
    write_indexes(output_root, documents)
    validate_local_image_links(output_root)
    return documents


def write_public_management_config(output_root: Path, management: dict[str, object]) -> None:
    public_keys = (
        "enabled", "gitlab_base_url", "project_id", "project_path", "target_branch",
        "journal_root", "branch_prefix", "oauth_client_id", "oauth_callback_path",
        "oauth_scope", "minimum_access_level", "site_url", "oauth_redirect_uri",
    )
    public = {key: management[key] for key in public_keys}
    serialized = json.dumps(public, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    scripts = output_root / "javascripts"
    scripts.mkdir(parents=True, exist_ok=True)
    scripts.joinpath("management-config.js").write_text(
        f"window.OPERATIONS_JOURNAL_MANAGEMENT={serialized};\n", encoding="utf-8"
    )


def display_timezone_label() -> str:
    offset = datetime.now(DISPLAY_TIMEZONE).strftime("%z")
    return f"UTC{offset[:3]}:{offset[3:]}"


def write_display_config(output_root: Path) -> None:
    serialized = json.dumps({"timezone": display_timezone_label()}, separators=(",", ":"))
    scripts = output_root / "javascripts"
    scripts.mkdir(parents=True, exist_ok=True)
    scripts.joinpath("display-config.js").write_text(
        f"window.OPERATIONS_JOURNAL_DISPLAY={serialized};\n", encoding="utf-8"
    )


def render_callback_page(output_root: Path, management: dict[str, object]) -> None:
    """Restrict the OAuth callback page's network access to the GitLab origin."""
    page = output_root / CALLBACK_PAGE
    text = page.read_text(encoding="utf-8")
    if GITLAB_ORIGIN_PLACEHOLDER not in text:
        raise ValueError(f"{page}: missing {GITLAB_ORIGIN_PLACEHOLDER} in Content-Security-Policy")
    gitlab = urlsplit(str(management["gitlab_base_url"]))
    page.write_text(
        text.replace(GITLAB_ORIGIN_PLACEHOLDER, f"{gitlab.scheme}://{gitlab.netloc}"), encoding="utf-8"
    )


def reset_generated_output(output_root: Path) -> None:
    """Replace only a directory previously created by this generator."""
    if output_root.exists():
        if not output_root.is_dir() or not (output_root / GENERATED_SENTINEL).is_file():
            raise ValueError(f"refusing to replace unmarked output directory: {output_root}")
        shutil.rmtree(output_root)
    output_root.mkdir(parents=True)
    (output_root / GENERATED_SENTINEL).write_text(
        "Generated by operations/site/scripts/prepare_site.py.\n", encoding="utf-8"
    )


def validate_local_image_links(output_root: Path) -> None:
    """Reject missing or escaping local Markdown image targets before MkDocs runs."""
    root = output_root.resolve()
    for markdown_file in sorted(root.rglob("*.md")):
        content = markdown_file.read_text(encoding="utf-8")
        content = FENCED_CODE_RE.sub("", content)
        for match in IMAGE_LINK_RE.finditer(content):
            raw_target = match.group(1).strip()
            parsed = urlsplit(raw_target)
            if parsed.scheme or raw_target.startswith(("#", "//")):
                continue
            path_text = unquote(parsed.path)
            if not path_text:
                continue
            candidate = (
                (root / path_text.lstrip("/"))
                if path_text.startswith("/")
                else (markdown_file.parent / path_text)
            ).resolve()
            if candidate != root and root not in candidate.parents:
                raise ValueError(f"{markdown_file}: image target escapes generated site: {raw_target}")
            if not candidate.is_file():
                raise ValueError(f"{markdown_file}: missing image target: {raw_target}")


def validate_bundle_originals(bundle: Path, journal_root: Path) -> None:
    metadata_path = bundle / "metadata.json"
    if not metadata_path.is_file():
        raise ValueError(f"{bundle}: originals require metadata.json")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if metadata.get("output", {}).get("raw_attachments_saved") is not True:
        raise ValueError(f"{metadata_path}: raw_attachments_saved must be true")
    expected = {
        item.get("repository_path"): item
        for item in metadata.get("source", {}).get("files", [])
        if item.get("repository_path")
    }
    repo_root = journal_root.parent.parent if journal_root.parent.name == "operations" else journal_root.parent
    total = 0
    found: set[str] = set()
    for original in sorted((bundle / "originals").iterdir()):
        if original.is_symlink() or not original.is_file():
            raise ValueError(f"{original}: originals must be regular files")
        if original.suffix.lower() not in ALLOWED_ORIGINAL_EXTENSIONS:
            raise ValueError(f"{original}: unsupported original extension")
        size = original.stat().st_size
        if size > MAX_ORIGINAL_BYTES:
            raise ValueError(f"{original}: original exceeds 20 MB")
        total += size
        repository_path = original.relative_to(repo_root).as_posix()
        item = expected.get(repository_path)
        if not item:
            raise ValueError(f"{original}: original is missing from metadata")
        if item.get("bytes") != size or item.get("sha256") != _sha256(original):
            raise ValueError(f"{original}: original metadata mismatch")
        found.add(repository_path)
    if total > MAX_BUNDLE_ORIGINAL_BYTES:
        raise ValueError(f"{bundle}: originals exceed 100 MB")
    if found != set(expected):
        raise ValueError(f"{metadata_path}: metadata references missing originals")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("journal"), help="journal source directory")
    parser.add_argument(
        "--output", type=Path, default=Path("operations/.work/site-src"),
        help="generated MkDocs source",
    )
    parser.add_argument(
        "--site-assets", type=Path, default=Path("operations/site/assets-src"),
        help="trusted site assets",
    )
    parser.add_argument("--publications", type=Path, help="build-time first-publication JSON")
    args = parser.parse_args()

    documents = prepare_site(args.source, args.output, args.site_assets, args.publications)
    print(f"prepared {len(documents)} document(s) in {args.output}")


if __name__ == "__main__":
    main()
