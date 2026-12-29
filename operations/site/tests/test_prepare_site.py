import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.prepare_site import (
    GENERATED_SENTINEL,
    first_paragraph,
    load_site_config,
    prepare_site,
    sanitize_markdown,
)


SITE_ASSETS = Path(__file__).resolve().parents[1] / "assets-src"

SAMPLE = """---
title: "Git worktree 筆記"
date: "2026-11-14"
category: "note"
tags: ["git", "workflow"]
summary: "用 worktree 同時開多個分支。"
source: "https://example.com/post"
source_kind: "web"
job_id: "0123456789abcdef0123456789abcdef"
---

開頭段落。 <img src=x onerror=alert(1)>

## 用法

<!-- internal marker -->
<script>alert('xss')</script>

![架構](assets/source-1/0.png)
"""


def write_note(journal: Path, folder: str, text: str) -> Path:
    bundle = journal / "documents" / folder
    bundle.mkdir(parents=True)
    bundle.joinpath("index.md").write_text(text, encoding="utf-8")
    return bundle


def note(title: str, day: str, *, category: str = "note", tags: str = "[]", extra: str = "", body: str = "內容。") -> str:
    return f'---\ntitle: "{title}"\ndate: "{day}"\ncategory: "{category}"\ntags: {tags}\n{extra}---\n\n{body}\n'


def make_bundle(root: Path) -> tuple[Path, Path]:
    journal = root / "journal"
    bundle = write_note(journal, "2026/11/git-worktree-notes", SAMPLE)
    asset = bundle / "assets" / "source-1" / "0.png"
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b"png")
    bundle.joinpath("source.md").write_text(
        '---\ntitle: "原始素材"\n---\n\n# Raw heading\n\nRawSourceNeedle\n', encoding="utf-8"
    )
    bundle.joinpath("metadata.json").write_text(json.dumps({
        "source": {"kind": "web", "reference": "https://example.com/post"},
        "output": {"source_notes": ["第 3 頁無法轉換"], "warnings": ["table span"]},
    }), encoding="utf-8")
    return journal, bundle


class PrepareSiteTests(TestCase):
    def test_article_page_is_sanitized_with_meta_and_source_details(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, _ = make_bundle(root)
            output = root / "site-src"

            documents = prepare_site(journal, output, SITE_ASSETS)

            self.assertEqual(len(documents), 1)
            page = (output / "documents/2026/11/git-worktree-notes/index.md").read_text(encoding="utf-8")
            self.assertTrue(page.startswith('---\ntitle: Git worktree 筆記\n---\n# Git worktree 筆記'))
            self.assertNotIn("<script>", page)
            self.assertNotIn("internal marker", page)
            self.assertIn("&lt;img src=x onerror=alert(1)&gt;", page)
            self.assertIn('<time datetime="2026-11-14">2026-11-14</time>', page)
            self.assertIn('href="../../../../categories/#note">筆記</a>', page)
            self.assertIn('href="../../../../tags/#git">#git</a>', page)
            self.assertIn("來源類型：網頁", page)
            self.assertIn('href="https://example.com/post"', page)
            self.assertIn("第 3 頁無法轉換", page)
            self.assertIn("table span", page)
            self.assertNotIn("job_id", page)
            self.assertNotIn("source_kind", page)
            self.assertTrue((output / "documents/2026/11/git-worktree-notes/assets/source-1/0.png").is_file())
            self.assertFalse((output / "documents/2026/11/git-worktree-notes/metadata.json").exists())

    def test_source_pages_are_hidden_unless_enabled(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, _ = make_bundle(root)
            output = root / "site-src"
            target = output / "documents/2026/11/git-worktree-notes"

            prepare_site(journal, output, SITE_ASSETS)
            self.assertFalse((target / "source.md").exists())
            self.assertNotIn("原始素材", (target / "index.md").read_text(encoding="utf-8"))

            enabled = {"title": "Trano", "tagline": "", "show_source_pages": True}
            with patch("scripts.prepare_site.load_site_config", return_value=enabled):
                prepare_site(journal, output, SITE_ASSETS)
            source = (target / "source.md").read_text(encoding="utf-8")
            self.assertIn("RawSourceNeedle", source)
            self.assertIn("## Raw heading", source)
            self.assertIn("search:\n  exclude: true", source)
            self.assertIn('href="source/"', (target / "index.md").read_text(encoding="utf-8"))

    def test_indexes_sort_by_date_and_group_by_year_month_category_and_tag(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal = root / "journal"
            write_note(journal, "2025/12/old", note("Old post", "2025-12-30", category="reading", tags='["books"]'))
            write_note(journal, "2026/11/new", note("New post", "2026-11-02", tags='["git", "books"]'))
            write_note(journal, "2026/11/newest", note("Newest post", "2026-11-14", category="howto"))
            output = root / "site-src"

            prepare_site(journal, output, SITE_ASSETS)

            home = (output / "index.md").read_text(encoding="utf-8")
            self.assertLess(home.index("Newest post"), home.index("New post"))
            self.assertLess(home.index("New post"), home.index("Old post"))
            self.assertIn("共 3 篇文章", home)
            self.assertIn('href="tags/#books">#books <small>2</small>', home)
            all_posts = (output / "documents/index.md").read_text(encoding="utf-8")
            self.assertLess(all_posts.index("## 2026"), all_posts.index("## 2025"))
            self.assertIn('href="../documents/2026/11/new/"', all_posts)
            archive = (output / "archive/index.md").read_text(encoding="utf-8")
            self.assertLess(archive.index("## 2026-11"), archive.index("## 2025-12"))
            categories = (output / "categories/index.md").read_text(encoding="utf-8")
            self.assertIn("## 筆記 {#note}", categories)
            self.assertLess(categories.index("{#note}"), categories.index("{#howto}"))
            self.assertLess(categories.index("{#howto}"), categories.index("{#reading}"))
            tags = (output / "tags/index.md").read_text(encoding="utf-8")
            self.assertIn("## #books {#books}", tags)

    def test_drafts_are_skipped_and_archived_notes_leave_indexes(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal = root / "journal"
            write_note(journal, "2026/11/draft", note("DraftNeedle", "2026-11-01", extra="draft: true\n"))
            write_note(journal, "2026/11/archived", note(
                "ArchivedNeedle", "2026-11-02", extra="lifecycle:\n  status: archived\n"
            ))
            output = root / "site-src"

            documents = prepare_site(journal, output, SITE_ASSETS)

            self.assertEqual([document.title for document in documents], ["ArchivedNeedle"])
            self.assertFalse((output / "documents/2026/11/draft").exists())
            archived = (output / "documents/2026/11/archived/index.md").read_text(encoding="utf-8")
            self.assertIn("search:\n  exclude: true", archived)
            self.assertIn("此篇已封存", archived)
            for index in ("index.md", "documents/index.md", "tags/index.md"):
                self.assertNotIn("ArchivedNeedle", (output / index).read_text(encoding="utf-8"))

    def test_hand_written_note_needs_only_title_date_and_category(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal = root / "journal"
            write_note(journal, "2026/11/plain", '---\ntitle: Plain\ndate: 2026-11-14\ncategory: thought\n---\n\n## 前言\n\n第一段 **重點** 與 [連結](https://example.com)。\n')
            output = root / "site-src"

            [document] = prepare_site(journal, output, SITE_ASSETS)

            self.assertEqual(document.summary, "第一段 重點 與 連結。")
            self.assertEqual(document.tags, ())

    def test_only_safe_front_matter_reaches_mkdocs(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal = root / "journal"
            write_note(journal, "2026/11/x", note(
                "<b>T</b>", "2026-11-14", extra='template: evil.html\ndescription: "<script>"\n'
            ))
            output = root / "site-src"

            prepare_site(journal, output, SITE_ASSETS)

            page = (output / "documents/2026/11/x/index.md").read_text(encoding="utf-8")
            header = page.split("---", 2)[1]
            self.assertNotIn("template", header)
            self.assertNotIn("description", header)
            self.assertIn("&lt;b&gt;T&lt;/b&gt;", header)

    def test_rejects_invalid_notes(self) -> None:
        cases = {
            "no front matter": ("# Title\n", "front matter"),
            "missing date": ('---\ntitle: x\ncategory: note\n---\n', "date"),
            "bad category": (note("x", "2026-11-14", category="report"), "unknown category"),
            "bad date": (note("x", "14/11/2026"), "YYYY-MM-DD"),
            "bad tags": (note("x", "2026-11-14", tags='"git"'), "tags"),
            "missing image": (note("x", "2026-11-14", body="![x](assets/missing.png)"), "missing image"),
        }
        for name, (text, message) in cases.items():
            with self.subTest(name), TemporaryDirectory() as temporary:
                root = Path(temporary)
                write_note(root / "journal", "2026/11/x", text)
                with self.assertRaisesRegex(ValueError, message):
                    prepare_site(root / "journal", root / "site-src", SITE_ASSETS)

    def test_math_keeps_less_than_signs_for_katex(self) -> None:
        self.assertEqual(sanitize_markdown("若 $a<b$ 則 1 < 2"), r"若 $a\lt b$ 則 1 &lt; 2")
        self.assertEqual(sanitize_markdown("$$\na<b\n$$"), "$$\na\\lt b\n$$")
        self.assertEqual(sanitize_markdown("`$a<b$`"), "`$a<b$`")
        self.assertIn("&lt;img", sanitize_markdown("$x$ <img src=x onerror=alert(1)>"))
        self.assertNotIn("<img", sanitize_markdown("$<img src=x onerror=alert(1)>$"))

    def test_image_syntax_inside_inline_code_is_not_a_missing_image(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_note(root / "journal", "2026/11/x", note("x", "2026-11-14", body="寫成 `![image](${url})` 即可。"))
            self.assertEqual(len(prepare_site(root / "journal", root / "site-src", SITE_ASSETS)), 1)

    def test_empty_journal_builds_and_is_repeatable(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "journal" / "documents").mkdir(parents=True)
            output = root / "site-src"
            self.assertEqual(prepare_site(root / "journal", output, SITE_ASSETS), [])
            self.assertEqual(prepare_site(root / "journal", output, SITE_ASSETS), [])
            self.assertTrue((output / GENERATED_SENTINEL).is_file())
            self.assertIn("目前還沒有文章", (output / "index.md").read_text(encoding="utf-8"))
            self.assertTrue((output / "about" / "index.md").is_file())

    def test_output_safety(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "journal" / "documents").mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "unsafe output"):
                prepare_site(root / "journal", root / "journal" / "out", SITE_ASSETS)
            (root / "existing").mkdir()
            with self.assertRaisesRegex(ValueError, "unmarked"):
                prepare_site(root / "journal", root / "existing", SITE_ASSETS)

    def test_site_config(self) -> None:
        config = load_site_config()
        self.assertTrue(config["title"])
        self.assertIs(config["show_source_pages"], False)

    def test_first_paragraph_skips_headings_code_and_lists(self) -> None:
        body = "## H\n\n```\ncode\n```\n\n- item\n\n" + "長" * 200
        self.assertEqual(first_paragraph(body), "長" * 160 + "…")

    def test_sanitizes_all_raw_html_tags(self) -> None:
        result = sanitize_markdown('<img src=x onerror=alert(1)> <img\nsrc=x onerror=alert(1)>')
        self.assertNotIn("<img", result)
        self.assertIn("&lt;img", result)

    def test_keeps_angle_brackets_inside_code(self) -> None:
        source = (
            "```sql\nSELECT * FROM t WHERE a < b AND c <> d;\n```\n\n"
            "Inline `List<string>` and <https://example.test/a> outside <b>bold</b>."
        )
        result = sanitize_markdown(source)
        self.assertIn("WHERE a < b AND c <> d;", result)
        self.assertIn("`List<string>`", result)
        self.assertIn("<https://example.test/a>", result)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", result)

    def test_unclosed_code_regions_do_not_bypass_escaping(self) -> None:
        for markdown in ("```\n<script>alert(1)</script>", "`<script>alert(1)</script>"):
            with self.subTest(markdown=markdown):
                self.assertNotIn("<script>", sanitize_markdown(markdown))

    def test_rejects_executable_markdown_link_schemes(self) -> None:
        for markdown in (
            "[click](javascript:alert(1))",
            "[nested [label]](javascript:alert(1))",
            r"[escaped \] label](javascript:alert(1))",
            "![image](data:text/html,boom)",
            "[use][reference]\n\n[reference]: javascript&#58;alert(1)",
        ):
            with self.subTest(markdown=markdown):
                with self.assertRaisesRegex(ValueError, "unsafe Markdown link scheme"):
                    sanitize_markdown(markdown)

        safe = sanitize_markdown("[web](https://example.test) [local](assets/image.png) [mail](mailto:a@example.test)")
        self.assertIn("https://example.test", safe)

    def test_allows_table_column_alignment(self) -> None:
        source = "| Left | Center | Right |\n| :--- | :---: | ---: |\n| a | b | c |\n"
        self.assertEqual(sanitize_markdown(source), source)

    def test_rejects_event_and_style_attributes_from_markdown_attr_lists(self) -> None:
        for markdown in (
            '![image](assets/image.png){ onerror="alert(1)" }',
            '[link](https://example.test){ onclick="alert(1)" }',
            '## Heading { style="background:url(javascript:alert(1))" }',
            '| a |\n| --- |\n| b { style="background:red" } |',
        ):
            with self.subTest(markdown=markdown):
                with self.assertRaisesRegex(ValueError, "unsafe Markdown-generated attribute"):
                    sanitize_markdown(markdown)


