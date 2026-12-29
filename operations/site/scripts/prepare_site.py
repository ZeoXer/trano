#!/usr/bin/env python3
"""Prepare a safe, generated MkDocs source tree for the Trano blog."""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import yaml
from markdown import markdown as render_markdown


HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>\n]*>|<![A-Za-z][^>\n]*>")
OPERATIONS_ROOT = Path(__file__).resolve().parents[2]
CATEGORIES_FILE = OPERATIONS_ROOT / "config" / "categories.json"
SITE_CONFIG_FILE = OPERATIONS_ROOT / "config" / "site.json"
TRUSTED_PAGES_ROOT = OPERATIONS_ROOT / "site" / "pages"
REQUIRED_METADATA = ("title", "date", "category")
LIFECYCLE_STATUSES = frozenset({"active", "archived"})
GENERATED_SENTINEL = ".trano-generated"
LEGACY_SENTINELS = (".operations-journal-generated",)
IMAGE_LINK_RE = re.compile(r"!\[[^\]]*\]\(\s*<?([^)>\s]+)>?(?:\s+[^)]*)?\)")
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
    "pymdownx.arithmatex", "pymdownx.details", "pymdownx.superfences", "pymdownx.tasklist",
    "pymdownx.tilde",
)
RENDER_EXTENSION_CONFIGS = {
    "pymdownx.arithmatex": {"generic": True, "inline_syntax": ["dollar"], "block_syntax": ["dollar"]},
    "pymdownx.tilde": {"subscript": False, "smart_delete": False},
}
# Math as pymdownx.arithmatex detects it: $$ blocks, and $…$ without inner edge spaces.
MATH_REGION_RE = re.compile(
    r"^\$\$.+?\$\$[ \t]*$|(?<![\\$])\$(?![\s$])[^$\n]*?(?<![\s\\])\$(?!\$)",
    re.MULTILINE | re.DOTALL,
)
TABLE_ALIGN_STYLE_RE = re.compile(r"text-align:\s*(?:left|center|right);?")
UNSAFE_RENDERED_TAGS = frozenset({
    "script", "style", "iframe", "frame", "frameset", "object", "embed", "applet",
    "form", "button", "textarea", "select", "link", "meta", "base", "svg", "math",
    "template", "noscript",
})
SOURCE_KIND_LABELS = {
    "chat": "對話紀錄",
    "slack": "Slack 討論",
    "web": "網頁",
    "file": "檔案",
    "note": "手寫筆記",
    # Bundles written before the generic source model.
    "slack_thread": "Slack 討論",
    "local": "檔案",
}
RECENT_POSTS = 10


@dataclass(frozen=True)
class Document:
    title: str
    published: date
    category: str
    category_label: str
    tags: tuple[str, ...]
    relative_path: Path
    summary: str
    lifecycle_status: str = "active"
    source_url: str | None = None
    source_label: str | None = None
    notices: tuple[str, ...] = ()
    has_source_page: bool = False

    @property
    def link(self) -> str:
        if self.relative_path.name == "index.md":
            public_path = self.relative_path.parent.as_posix() + "/"
        else:
            public_path = self.relative_path.with_suffix("").as_posix() + "/"
        return quote(public_path, safe="/")

    @property
    def root_prefix(self) -> str:
        """Relative path from the document's page back to the site root."""
        depth = len(self.relative_path.parent.parts)
        if self.relative_path.name != "index.md":
            depth += 1
        return "../" * depth

    @property
    def is_active(self) -> bool:
        return self.lifecycle_status == "active"

    @property
    def month(self) -> str:
        return f"{self.published:%Y-%m}"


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
        if not re.fullmatch(r"[a-z][a-z0-9-]*", value) or not label or not description or value in categories:
            raise ValueError(f"{path}: invalid or duplicate category: {value!r}")
        categories[value] = {"label": label, "description": description}
    return categories


def load_site_config(path: Path = SITE_CONFIG_FILE) -> dict[str, object]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: site config must be an object")
    title = str(raw.get("title", "")).strip()
    if not title:
        raise ValueError(f"{path}: title is required")
    return {
        "title": title,
        "tagline": str(raw.get("tagline", "")).strip(),
        "show_source_pages": raw.get("show_source_pages") is True,
    }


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
    # An entity would reach KaTeX as literal text, so spell '<' as a TeX command.
    text = MATH_REGION_RE.sub(lambda match: match.group(0).replace("<", r"\lt "), text)
    escaped_tags = HTML_TAG_RE.sub(lambda match: html.escape(match.group(0)), text)
    # Escaping every remaining '<' also covers multiline or malformed HTML tags,
    # which a tag-shaped regular expression cannot parse safely.
    return escaped_tags.replace("<", "&lt;")


def validate_rendered_markdown(markdown: str) -> None:
    """Render with the site's extensions and reject executable HTML output."""
    rendered = render_markdown(
        markdown, extensions=list(RENDER_EXTENSIONS), extension_configs=RENDER_EXTENSION_CONFIGS
    )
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


def anchor(value: str) -> str:
    """A stable ASCII heading id for category and tag sections."""
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return slug or "x" + value.encode("utf-8").hex()[:12]


def markdown_text(value: str) -> str:
    escaped = html.escape(value.replace("\n", " "), quote=False)
    return re.sub(r"([\\`*_{}\[\]()#+.!|\-])", r"\\\1", escaped)


def first_paragraph(body: str) -> str:
    """Plain-text excerpt from the first prose paragraph of a hand-written note."""
    masked = CODE_REGION_RE.sub("", HTML_COMMENT_RE.sub("", body))
    for block in re.split(r"\n\s*\n", masked):
        text = block.strip()
        if not text or text.startswith(("#", "!!!", "|", ">", "- ", "* ", "1.", "![", "<")):
            continue
        text = IMAGE_LINK_RE.sub("", text)
        text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
        text = re.sub(r"[*_`]", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        if text:
            return text[:160] + ("…" if len(text) > 160 else "")
    return ""


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _parse_date(value: object, source_file: Path) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as error:
        raise ValueError(f"{source_file}: date must use YYYY-MM-DD") from error


def _bundle_metadata(bundle: Path) -> dict:
    path = bundle / "metadata.json"
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return raw if isinstance(raw, dict) else {}


def parse_document(
    source_file: Path,
    journal_root: Path,
    categories: dict[str, dict[str, str]],
    site: dict[str, object],
) -> tuple[Document, str] | None:
    """Return the document and its safe page, or None for a draft."""
    raw = source_file.read_text(encoding="utf-8")
    _, metadata, body = split_front_matter(raw, source_file)
    missing = [key for key in REQUIRED_METADATA if key not in metadata]
    if missing:
        raise ValueError(f"{source_file}: missing front matter fields: {', '.join(missing)}")
    if metadata.get("draft") is True:
        return None

    title = str(metadata["title"]).strip()
    category = str(metadata["category"]).strip()
    if not title or not category:
        raise ValueError(f"{source_file}: title and category cannot be empty")
    if category not in categories:
        raise ValueError(f"{source_file}: unknown category: {category}")
    raw_tags = metadata.get("tags") or []
    if not isinstance(raw_tags, list) or not all(isinstance(tag, str) and tag.strip() for tag in raw_tags):
        raise ValueError(f"{source_file}: tags must be a list of non-empty strings")
    lifecycle = metadata.get("lifecycle") or {}
    if not isinstance(lifecycle, dict):
        raise ValueError(f"{source_file}: lifecycle must be an object")
    lifecycle_status = str(lifecycle.get("status", "active")).strip()
    if lifecycle_status not in LIFECYCLE_STATUSES:
        raise ValueError(f"{source_file}: unsupported lifecycle status: {lifecycle_status}")

    bundle = _bundle_metadata(source_file.parent)
    source_meta = bundle.get("source") if isinstance(bundle.get("source"), dict) else {}
    output_meta = bundle.get("output") if isinstance(bundle.get("output"), dict) else {}
    kind = str(metadata.get("source_kind") or source_meta.get("kind") or source_meta.get("type") or "")
    notices = tuple(dict.fromkeys(
        str(item) for item in [*output_meta.get("source_notes", []), *output_meta.get("warnings", [])] if str(item).strip()
    ))
    summary = _optional_text(metadata.get("summary")) or first_paragraph(body)

    document = Document(
        title=title,
        published=_parse_date(metadata["date"], source_file),
        category=category,
        category_label=categories[category]["label"],
        tags=tuple(dict.fromkeys(tag.strip() for tag in raw_tags)),
        relative_path=source_file.relative_to(journal_root),
        summary=re.sub(r"\s+", " ", summary),
        lifecycle_status=lifecycle_status,
        source_url=safe_source_url(metadata.get("source")) or safe_source_url(source_meta.get("reference")),
        source_label=SOURCE_KIND_LABELS.get(kind),
        notices=notices,
        has_source_page=bool(site["show_source_pages"]) and (source_file.parent / "source.md").is_file(),
    )
    exclude = not document.is_active or (isinstance(metadata.get("search"), dict) and metadata["search"].get("exclude") is True)
    page = (
        _public_front_matter(title, exclude_from_search=exclude)
        + _document_header(document)
        + sanitize_markdown(body.strip())
        + "\n"
        + _document_footer(document)
    )
    return document, page


def _public_front_matter(title: str, *, exclude_from_search: bool) -> str:
    """Pass MkDocs only the front matter the site needs.

    The theme renders front matter without HTML escaping, and keys such as
    template or description change the generated page, so note front matter
    never reaches MkDocs as-is.
    """
    public: dict[str, object] = {"title": html.escape(title)}
    if exclude_from_search:
        public["search"] = {"exclude": True}
    dumped = yaml.safe_dump(public, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{dumped}\n---\n"


def _tag_links(document: Document, prefix: str) -> str:
    return "".join(
        f'<a class="knowledge-tag" href="{prefix}tags/#{anchor(tag)}">#{html.escape(tag)}</a>'
        for tag in document.tags
    )


def _document_header(document: Document, *, source_page: bool = False) -> str:
    prefix = document.root_prefix + ("../" if source_page else "")
    meta = (
        '<p class="knowledge-post-meta">'
        f'<time datetime="{document.published.isoformat()}">{document.published.isoformat()}</time>'
        f'<a href="{prefix}categories/#{anchor(document.category)}">{html.escape(document.category_label)}</a>'
        f'{_tag_links(document, prefix)}'
        "</p>"
    )
    archived = ""
    if not document.is_active:
        archived = (
            '<aside class="knowledge-lifecycle knowledge-lifecycle--archived">'
            "<strong>此篇已封存</strong><span>不會出現在文章列表與搜尋結果中。</span></aside>"
        )
    title = markdown_text(document.title) + (" · 原始素材" if source_page else "")
    back = f'<p><a href="../">← 回到文章</a></p>' if source_page else ""
    return f"# {title}\n\n{meta}{archived}{back}\n\n"


def _document_footer(document: Document) -> str:
    items = []
    if document.source_label:
        items.append(f"<li>來源類型：{html.escape(document.source_label)}</li>")
    if document.source_url:
        host = urlsplit(document.source_url).hostname or document.source_url
        items.append(
            f'<li>來源：<a href="{html.escape(document.source_url, quote=True)}" rel="noopener">{html.escape(host)}</a></li>'
        )
    items.extend(f"<li>{html.escape(notice)}</li>" for notice in document.notices)
    if document.has_source_page:
        items.append('<li><a href="source/">查看整理前的原始素材</a></li>')
    if not items:
        return ""
    return (
        '\n<details class="knowledge-source-details"><summary>來源與備註</summary><ul>'
        + "".join(items)
        + "</ul></details>\n"
    )


def prepare_source_page(source_file: Path, document: Document) -> str:
    _, _, body = split_front_matter(source_file.read_text(encoding="utf-8"), source_file)
    # Converted material may contain several H1s; keep them all in the page TOC.
    parts, last = [], 0
    for match in CODE_REGION_RE.finditer(body):
        parts.extend([re.sub(r"^# ", "## ", body[last:match.start()], flags=re.MULTILINE), match.group(0)])
        last = match.end()
    parts.append(re.sub(r"^# ", "## ", body[last:], flags=re.MULTILINE))
    return (
        _public_front_matter("原始素材：" + document.title, exclude_from_search=True)
        + _document_header(document, source_page=True)
        + sanitize_markdown("".join(parts).strip())
        + "\n"
    )


def post_list(documents: list[Document], *, prefix: str = "", show_category: bool = True) -> list[str]:
    if not documents:
        return ['<p class="knowledge-lead">目前還沒有文章。</p>']
    rows = []
    for document in documents:
        link = html.escape(prefix + document.link, quote=True)
        meta = document.published.isoformat()
        if show_category:
            meta += " · " + document.category_label
        rows.append(
            '<li class="knowledge-list__item">'
            f'<a class="knowledge-list__title" href="{link}">{html.escape(document.title)}</a>'
            f'<p class="knowledge-list__meta">{html.escape(meta)}</p>'
            + (f'<p class="knowledge-list__summary">{html.escape(document.summary)}</p>' if document.summary else "")
            + "</li>"
        )
    return ['<ul class="knowledge-list">', *rows, "</ul>"]


def category_grid(documents: list[Document], categories: dict[str, dict[str, str]], *, prefix: str = "") -> list[str]:
    counts: dict[str, int] = {}
    for document in documents:
        counts[document.category] = counts.get(document.category, 0) + 1
    cards = []
    for value, info in categories.items():
        if not counts.get(value):
            continue
        cards.append(
            f'<a class="knowledge-category" href="{prefix}categories/#{anchor(value)}">'
            f'<span class="knowledge-category__icon" aria-hidden="true">{html.escape(info["label"][:1])}</span>'
            f'<span><strong>{html.escape(info["label"])}</strong><small>{counts[value]} 篇</small></span>'
            '<span class="knowledge-category__arrow" aria-hidden="true">→</span>'
            "</a>"
        )
    return ['<div class="knowledge-categories">', *cards, "</div>"] if cards else []


def tag_cloud(documents: list[Document], *, prefix: str = "") -> list[str]:
    counts: dict[str, int] = {}
    for document in documents:
        for tag in document.tags:
            counts[tag] = counts.get(tag, 0) + 1
    if not counts:
        return []
    links = "".join(
        f'<a class="knowledge-tag" href="{prefix}tags/#{anchor(tag)}">#{html.escape(tag)} <small>{count}</small></a>'
        for tag, count in sorted(counts.items(), key=lambda item: (-item[1], item[0].casefold()))
    )
    return [f'<p class="knowledge-tags">{links}</p>']


def generated_page(title: str, lines: list[str], *, show_heading: bool = True) -> str:
    content = ["---", f'title: "{title}"', "search:", "  exclude: true", "---", ""]
    if show_heading:
        content.extend([f"# {title}", ""])
    content.extend(lines)
    return "\n".join(content).rstrip() + "\n"


def _write(output_root: Path, relative: str, text: str) -> None:
    path = output_root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_indexes(
    output_root: Path,
    documents: list[Document],
    categories: dict[str, dict[str, str]],
    site: dict[str, object],
) -> None:
    posts = sorted(
        (document for document in documents if document.is_active),
        key=lambda item: (item.published, item.title),
        reverse=True,
    )
    tagline = f'<p>{html.escape(str(site["tagline"]))}</p>' if site["tagline"] else ""
    home = [
        '<section class="knowledge-hero">',
        f'<h1 class="knowledge-home-title">{html.escape(str(site["title"]))}</h1>',
        tagline,
        '<a class="knowledge-search" href="?q=" data-knowledge-search><span aria-hidden="true">⌕</span><span>搜尋筆記……</span><kbd>搜尋</kbd></a>',
        "</section>",
        '<div class="knowledge-section-heading knowledge-section-heading--compact"><h2>最新文章</h2><a href="documents/">所有文章 →</a></div>',
        *post_list(posts[:RECENT_POSTS]),
    ]
    if posts:
        home += [
            '<div class="knowledge-section-heading"><h2>分類</h2><a href="categories/">所有分類 →</a></div>',
            *category_grid(posts, categories),
            '<div class="knowledge-section-heading"><h2>標籤</h2><a href="tags/">所有標籤 →</a></div>',
            *tag_cloud(posts),
        ]
    home.append(f'<p class="knowledge-count">共 {len(posts)} 篇文章</p>')
    _write(output_root, "index.md", generated_page("首頁", home, show_heading=False))

    by_year: list[str] = []
    for year in sorted({document.published.year for document in posts}, reverse=True):
        by_year += [f"## {year}", "", *post_list([d for d in posts if d.published.year == year], prefix="../"), ""]
    _write(output_root, "documents/index.md", generated_page("所有文章", by_year or post_list([])))

    by_month: list[str] = []
    for month in sorted({document.month for document in posts}, reverse=True):
        by_month += [f"## {month}", "", *post_list([d for d in posts if d.month == month], prefix="../"), ""]
    _write(output_root, "archive/index.md", generated_page("年月索引", by_month or post_list([])))

    by_category: list[str] = []
    for value, info in categories.items():
        selected = [d for d in posts if d.category == value]
        if selected:
            by_category += [
                f"## {markdown_text(info['label'])} {{#{anchor(value)}}}", "",
                *post_list(selected, prefix="../", show_category=False), "",
            ]
    _write(output_root, "categories/index.md", generated_page("分類", by_category or post_list([])))

    by_tag: list[str] = []
    for tag in sorted({tag for document in posts for tag in document.tags}, key=str.casefold):
        by_tag += [
            f"## #{markdown_text(tag)} {{#{anchor(tag)}}}", "",
            *post_list([d for d in posts if tag in d.tags], prefix="../"), "",
        ]
    _write(output_root, "tags/index.md", generated_page("標籤", by_tag or post_list([])))


def prepare_site(journal_root: Path, output_root: Path, site_assets: Path) -> list[Document]:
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
    site = load_site_config()

    documents: list[Document] = []
    for source_file in sorted(document_root.rglob("index.md")):
        parsed = parse_document(source_file, journal_root, categories, site)
        if parsed is None:
            continue
        document, page = parsed
        destination = output_root / document.relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(page, encoding="utf-8")
        if document.has_source_page:
            destination.with_name("source.md").write_text(
                prepare_source_page(source_file.parent / "source.md", document), encoding="utf-8"
            )
        bundled_assets = source_file.parent / "assets"
        if bundled_assets.is_dir():
            shutil.copytree(bundled_assets, destination.parent / "assets")
        documents.append(document)

    for asset_directory in ("stylesheets", "javascripts", "images"):
        source = site_assets / asset_directory
        if source.is_dir():
            shutil.copytree(source, output_root / asset_directory)
    if TRUSTED_PAGES_ROOT.is_dir():
        shutil.copytree(TRUSTED_PAGES_ROOT, output_root, dirs_exist_ok=True)
    write_indexes(output_root, documents, categories, site)
    validate_local_image_links(output_root)
    return documents


def reset_generated_output(output_root: Path) -> None:
    """Replace only a directory previously created by this generator."""
    if output_root.exists():
        markers = (GENERATED_SENTINEL, *LEGACY_SENTINELS)
        if not output_root.is_dir() or not any((output_root / name).is_file() for name in markers):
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
        content = CODE_REGION_RE.sub("", markdown_file.read_text(encoding="utf-8"))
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("operations/journal"), help="journal source directory")
    parser.add_argument(
        "--output", type=Path, default=Path("operations/.work/site-src"), help="generated MkDocs source",
    )
    parser.add_argument(
        "--site-assets", type=Path, default=Path("operations/site/assets-src"), help="trusted site assets",
    )
    args = parser.parse_args()

    documents = prepare_site(args.source, args.output, args.site_assets)
    print(f"prepared {len(documents)} note(s) in {args.output}")


if __name__ == "__main__":
    main()
