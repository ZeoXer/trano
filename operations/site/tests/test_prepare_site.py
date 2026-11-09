import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import yaml

from scripts.prepare_site import (
    GENERATED_SENTINEL,
    MANAGEMENT_FILE,
    load_management_config,
    load_site_url,
    prepare_site,
    sanitize_markdown,
    validate_bundle_originals,
)


SAMPLE = """---
title: "Test document"
date: "2026-08-19"
category: "report"
tags: ["team", "test"]
job_id: "0123456789abcdef0123456789abcdef"
---

## 摘要

This is a test summary. <img src=x onerror=alert(1)>

## 重點

<!-- internal marker -->
<script>alert('xss')</script>

![](assets/source-1/0.png)
"""


def make_bundle(root: Path, *, with_asset: bool = True) -> tuple[Path, Path]:
    journal = root / "journal"
    bundle = journal / "documents" / "2026" / "08" / "test-job-01234567"
    bundle.mkdir(parents=True)
    bundle.joinpath("index.md").write_text(SAMPLE, encoding="utf-8")
    if with_asset:
        asset = bundle / "assets" / "source-1" / "0.png"
        asset.parent.mkdir(parents=True)
        asset.write_bytes(b"png")
    return journal, bundle


def add_original(bundle: Path, journal: Path, *, name: str = "01-source.pdf", data: bytes = b"pdf") -> Path:
    original = bundle / "originals" / name
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(data)
    repository_path = original.relative_to(journal.parent).as_posix()
    bundle.joinpath("metadata.json").write_text(
        json.dumps({
            "source": {"files": [{
                "repository_path": repository_path,
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }]},
            "output": {"raw_attachments_saved": True},
        }),
        encoding="utf-8",
    )
    return original


class PrepareSiteTests(TestCase):
    def test_source_notes_are_folded_and_generated_attachment_footer_is_not_repeated(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, bundle = make_bundle(root)
            add_original(bundle, journal)
            bundle.joinpath("source.md").write_text('---\ntitle: Source\n---\n\nFull text\n')
            footer = '''
## 來源備註

- 部分圖表未辨識

## 來源

!!! info "原始資料"
    以下為本篇整理的來源。轉換原文保存完整的來源文字、投影片內容與 Slack 對話，可用於核對上方整理結果。

    [查看完整轉換原文 →](source.md){ .md-button }

### 原始附件

- [source.pdf](originals/01-source.pdf){ download } — 3 bytes
'''
            bundle.joinpath("index.md").write_text(SAMPLE + footer)
            output = root / "output"
            prepare_site(journal, output, root / "assets-src")
            detail = (output / bundle.relative_to(journal) / "index.md").read_text()
            self.assertEqual(detail.count("originals/01-source.pdf"), 1)
            self.assertNotIn("## 來源", detail)
            details_start = detail.index('<details class="knowledge-source-details">')
            self.assertLess(details_start, detail.index("部分圖表未辨識"))
            self.assertLess(detail.index("部分圖表未辨識"), detail.index("</details>"))
            self.assertIn("## 來源備註", bundle.joinpath("index.md").read_text())
            # A custom source explanation must not be mistaken for boilerplate.
            bundle.joinpath("index.md").write_text(SAMPLE + footer + "\nAdditional source context.\n")
            prepare_site(journal, output, root / "assets-src")
            detail = (output / bundle.relative_to(journal) / "index.md").read_text()
            self.assertIn("Additional source context.", detail)
            self.assertIn("## 來源", detail)

    def test_reading_defaults_and_fulltext_inherit_parent_visibility(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, bundle = make_bundle(root)
            bundle.joinpath("source.md").write_text('---\ntitle: Full text\nsearch:\n  exclude: true\n---\n\n## Detail\n\nFulltextOnlyToken\n')
            for format_name, mode in (("PPT", "auto"), ("網頁", "auto"), ("Markdown", "auto"), ("Word", "auto"), ("PDF", "fulltext"), ("Markdown", "note"), ("Slack 討論", "summary")):
                bundle.joinpath("index.md").write_text(SAMPLE.replace('---\n\n## 摘要', f'content:\n  source_format: {format_name}\n  reading_mode: {mode}\n---\n\n## 摘要'))
                document = prepare_site(journal, root / "output", root / "assets-src")[0]
                self.assertEqual(document.entry_link, document.link)
                self.assertEqual(document.reading_mode, "summary")
                fulltext = (root / "output" / bundle.relative_to(journal) / "source.md").read_text()
                self.assertNotIn("exclude: true", fulltext)
                self.assertIn("FulltextOnlyToken", fulltext)
                self.assertIn('aria-label="閱讀版本"', fulltext)
                detail = (root / "output" / bundle.relative_to(journal) / "index.md").read_text()
                self.assertIn('href="source/"', detail)
            bundle.joinpath("index.md").write_text(SAMPLE.replace('---\n\n## 摘要', 'lifecycle:\n  status: archived\n---\n\n## 摘要'))
            prepare_site(journal, root / "output", root / "assets-src")
            fulltext = (root / "output" / bundle.relative_to(journal) / "source.md").read_text()
            self.assertIn("exclude: true", fulltext)
            self.assertIn("此文件已封存", fulltext)

    def test_missing_fulltext_and_unsafe_source_have_no_broken_entry(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, bundle = make_bundle(root)
            bundle.joinpath("index.md").write_text(SAMPLE.replace('---\n\n## 摘要', 'source: "javascript:alert(1)"\ncontent:\n  source_format: Markdown\n  notice: 部分頁面缺失\n---\n\n## 摘要'))
            document = prepare_site(journal, root / "output", root / "assets-src")[0]
            self.assertEqual(document.entry_link, document.link)
            detail = (root / "output" / bundle.relative_to(journal) / "index.md").read_text()
            self.assertNotIn('aria-label="閱讀版本"', detail)
            self.assertNotIn('href="javascript:', detail)
            self.assertIn("部分頁面缺失", detail)

    def test_indexes_sort_by_merge_time_and_group_by_taipei_month(self) -> None:
        from dataclasses import replace
        from datetime import datetime
        from scripts.prepare_site import Publication, write_indexes
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, _ = make_bundle(root)
            output = root / "output"
            original = prepare_site(journal, output, root / "assets-src")[0]
            older = replace(original, title="Older merge", publication=Publication(
                "Alice", datetime.fromisoformat("2026-09-30T12:00:00+00:00"),
            ))
            newer = replace(original, title="Newer merge", publication=Publication(
                "Leo", datetime.fromisoformat("2026-09-30T20:00:00+00:00"),
            ))
            unknown = replace(original, title="Unknown merge")
            write_indexes(output, [unknown, older, newer])
            listing = (output / "documents/index.md").read_text()
            self.assertLess(listing.index("Newer merge"), listing.index("Older merge"))
            self.assertLess(listing.index("Older merge"), listing.index("Unknown merge"))
            archive = (output / "archive/index.md").read_text()
            self.assertLess(archive.index("## 2026-10"), archive.index("Newer merge"))
            self.assertLess(archive.index("Newer merge"), archive.index("## 2026-09"))
            self.assertLess(archive.index("## 合併時間未取得"), archive.index("Unknown merge"))

    def test_publication_is_shown_on_detail_cards_and_indexes(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, bundle = make_bundle(root)
            publication_file = root / "publications.json"
            publication_file.write_text(json.dumps({"0123456789abcdef0123456789abcdef": {
                "name": "Alice <Admin>", "merged_at": "2026-10-12T06:14:49Z",
            }}))
            output = root / "output"
            prepare_site(journal, output, root / "assets-src", publication_file)
            detail = (output / bundle.relative_to(journal) / "index.md").read_text()
            self.assertIn("Alice &lt;Admin&gt;", detail)
            self.assertIn("2026-10-12 14:14:49", detail)
            self.assertIn("合併時間（UTC+08:00）", detail)
            self.assertNotIn("14:14:49 (UTC", detail)
            display = (output / "javascripts/display-config.js").read_text()
            self.assertIn('"timezone":"UTC+08:00"', display)
            self.assertNotIn("收錄日期", detail)
            self.assertIn("合併時間", detail)
            self.assertNotIn("發布日期", detail)
            self.assertNotIn("發布時間", detail)
            archive = (output / "archive/index.md").read_text()
            self.assertIn("## 2026-10", archive)
            self.assertNotIn("## 2026-08", archive)
            self.assertNotIn("查看發布 MR", detail)
            self.assertNotIn("<Admin>", detail)
            for page in ("index.md", "documents/index.md", "categories/index.md", "archive/index.md", "tags/index.md"):
                self.assertIn("Alice", (output / page).read_text())
            self.assertFalse((output / "publications.json").exists())

    def test_missing_publication_has_explicit_placeholder(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, bundle = make_bundle(root)
            output = root / "output"
            prepare_site(journal, output, root / "assets-src")
            detail = (output / bundle.relative_to(journal) / "index.md").read_text()
            self.assertIn("發布者未取得", detail)
            self.assertIn("合併時間未取得", detail)
            self.assertNotIn("收錄日期", detail)
            self.assertNotIn("查看發布 MR", detail)

    def test_publication_rejects_missing_fields_and_naive_time(self) -> None:
        from scripts.prepare_site import load_publications
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "publications.json"
            for row in ({"name": " ", "merged_at": "2026-10-12T06:14:49Z"}, {"name": "Test", "merged_at": "2026-10-12T06:14:49"}):
                path.write_text(json.dumps({"0123456789abcdef0123456789abcdef": row}))
                with self.assertRaises(ValueError):
                    load_publications(path)

    def test_prepares_indexes_assets_styles_and_excludes_metadata(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, bundle = make_bundle(root)
            bundle.joinpath("metadata.json").write_text('{"secret": true}', encoding="utf-8")
            styles = root / "assets-src" / "stylesheets"
            styles.mkdir(parents=True)
            styles.joinpath("extra.css").write_text("img {}", encoding="utf-8")

            # Render with management enabled regardless of whether the deployed
            # config has an OAuth client yet.
            management_file = root / "site_management.json"
            management = json.loads(MANAGEMENT_FILE.read_text(encoding="utf-8"))
            management.update(enabled=True, oauth_client_id="test-client-id")
            management_file.write_text(json.dumps(management), encoding="utf-8")
            with patch(
                "scripts.prepare_site.load_management_config",
                lambda: load_management_config(management_file),
            ):
                documents = prepare_site(journal, root / "output", root / "assets-src")

            self.assertEqual(len(documents), 1)
            for relative in ("index.md", "archive/index.md", "categories/index.md", "tags/index.md"):
                self.assertTrue((root / "output" / relative).is_file())
            published = root / "output" / "documents" / "2026" / "08" / "test-job-01234567"
            self.assertTrue((published / "assets" / "source-1" / "0.png").is_file())
            self.assertFalse((published / "metadata.json").exists())
            self.assertTrue((root / "output" / "stylesheets" / "extra.css").is_file())
            self.assertTrue((root / "output" / GENERATED_SENTINEL).is_file())

            rendered = (published / "index.md").read_text(encoding="utf-8")
            self.assertNotIn("internal marker", rendered)
            self.assertIn("&lt;script&gt;", rendered)
            self.assertNotIn("<script>", rendered)
            self.assertIn("合併時間", rendered)
            self.assertNotIn("適用性待確認", rendered)
            self.assertNotIn("knowledge-validity", rendered)
            self.assertIn("data-journal-feedback", rendered)
            self.assertIn("data-journal-action=\"archive\"", rendered)
            self.assertIn("data-journal-action=\"delete\"", rendered)
            self.assertIn("data-help=\"建立封存 MR", rendered)
            self.assertIn("data-help=\"建立刪除 MR", rendered)
            home = (root / "output" / "index.md").read_text(encoding="utf-8")
            self.assertIn('href="documents/2026/08/test-job-01234567/"', home)
            self.assertIn('href="categories/#report"', home)
            self.assertIn("1 篇文件", home)
            self.assertIn("Report", home)
            public_config = (root / "output" / "javascripts" / "management-config.js").read_text()
            self.assertIn('"enabled":true', public_config)
            self.assertNotIn("secret", public_config.casefold())
            self.assertIn(
                '"oauth_redirect_uri":"https://pages.example.com/trano/manage/callback/"',
                public_config,
            )
            callback = (root / "output" / "manage" / "callback" / "index.html").read_text(encoding="utf-8")
            self.assertIn("connect-src https://gitlab.example.com;", callback)
            self.assertNotIn("{{GITLAB_ORIGIN}}", callback)
            self.assertIn('<meta name="referrer" content="no-referrer">', callback)

    def test_archived_document_remains_directly_available_but_leaves_indexes(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, bundle = make_bundle(root)
            archived = SAMPLE.replace(
                "job_id: \"0123456789abcdef0123456789abcdef\"\n",
                "job_id: \"0123456789abcdef0123456789abcdef\"\n"
                "lifecycle:\n"
                "  status: archived\n"
                "  archived_at: \"2026-10-01T00:00:00Z\"\n"
                "  archived_by: \"maintainer\"\n"
                "  reason: \"Outdated\"\n",
            )
            bundle.joinpath("index.md").write_text(archived, encoding="utf-8")

            prepare_site(journal, root / "output", root / "assets-src")

            published = root / "output" / "documents" / "2026" / "08" / "test-job-01234567" / "index.md"
            rendered = published.read_text(encoding="utf-8")
            self.assertIn("此文件已封存", rendered)
            self.assertIn("exclude: true", rendered)
            self.assertNotIn("Test document", (root / "output" / "index.md").read_text())
            self.assertNotIn("Test document", (root / "output" / "documents" / "index.md").read_text())
            self.assertNotIn("2026-08", (root / "output" / "archive" / "index.md").read_text())
            self.assertNotIn("#test", (root / "output" / "tags" / "index.md").read_text())

    def test_only_safe_front_matter_reaches_mkdocs(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, bundle = make_bundle(root)
            hostile = SAMPLE.replace(
                'title: "Test document"\n',
                'title: "Q3</title><script>alert(1)</script>"\n'
                'description: "\\"><script>alert(2)</script>"\n'
                'template: "redirect.html"\n'
                'location: "javascript:alert(3)"\n'
                'hide: ["navigation"]\n',
            )
            bundle.joinpath("index.md").write_text(hostile, encoding="utf-8")
            bundle.joinpath("source.md").write_text(
                '---\ntitle: "<script>alert(4)</script>"\ntemplate: "redirect.html"\n---\nsource\n',
                encoding="utf-8",
            )

            prepare_site(journal, root / "output", root / "assets-src")

            published = root / "output" / "documents" / "2026" / "08" / "test-job-01234567"
            for page in ("index.md", "source.md"):
                with self.subTest(page=page):
                    text = published.joinpath(page).read_text(encoding="utf-8")
                    header = text.split("---\n", 2)[1]
                    keys = set(yaml.safe_load(header))
                    self.assertIn("title", keys)
                    self.assertLessEqual(keys, {"title", "search"})
                    self.assertNotIn("<script>", header)
                    self.assertNotIn("javascript:", header)
            index_header = published.joinpath("index.md").read_text(encoding="utf-8").split("---\n", 2)[1]
            self.assertIn("Q3&lt;/title&gt;&lt;script&gt;", index_header)

    def test_explicit_content_notice_is_shown_without_generic_status(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, bundle = make_bundle(root)
            noticed = SAMPLE.replace(
                "job_id: \"0123456789abcdef0123456789abcdef\"\n",
                "job_id: \"0123456789abcdef0123456789abcdef\"\n"
                "content:\n"
                "  source_date: \"2020\"\n"
                "  notice: \"Old interface\"\n",
            )
            bundle.joinpath("index.md").write_text(noticed, encoding="utf-8")
            prepare_site(journal, root / "output", root / "assets-src")
            rendered = (root / "output" / "documents" / "2026" / "08" / "test-job-01234567" / "index.md").read_text()
            self.assertIn("來源日期", rendered)
            self.assertIn("Old interface", rendered)
            self.assertNotIn("適用性待確認", rendered)

    def test_prepares_document_bundle_with_source_and_original(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, bundle = make_bundle(root)
            bundle.joinpath("source.md").write_text(
                """---
title: "Source: Test document"
search:
  exclude: true
---

[Back](index.md)

Raw body <script>alert('xss')</script>
""",
                encoding="utf-8",
            )
            add_original(bundle, journal)

            prepare_site(journal, root / "output", root / "assets-src")

            published = root / "output" / "documents" / "2026" / "08" / "test-job-01234567"
            self.assertTrue((published / "source.md").is_file())
            self.assertTrue((published / "originals" / "01-source.pdf").is_file())
            self.assertFalse((published / "metadata.json").exists())
            source_page = (published / "source.md").read_text(encoding="utf-8")
            self.assertNotIn("exclude: true", source_page)
            self.assertIn("&lt;script&gt;", source_page)

    def test_supports_empty_journal_and_is_repeatable(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal = root / "journal"
            (journal / "documents").mkdir(parents=True)
            output = root / "output"

            self.assertEqual(prepare_site(journal, output, root / "assets-src"), [])
            first = (output / "index.md").read_bytes()
            self.assertEqual(prepare_site(journal, output, root / "assets-src"), [])
            self.assertEqual((output / "index.md").read_bytes(), first)
            self.assertIn("目前尚無內容", first.decode())
            self.assertNotIn("knowledge-card__title", first.decode())

    def test_rejects_document_without_front_matter(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "journal" / "documents" / "bad" / "index.md"
            source.parent.mkdir(parents=True)
            source.write_text("# no metadata", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "missing YAML front matter"):
                prepare_site(root / "journal", root / "output", root / "assets-src")

    def test_rejects_missing_local_image(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, _ = make_bundle(root, with_asset=False)
            with self.assertRaisesRegex(ValueError, "missing image target"):
                prepare_site(journal, root / "output", root / "assets-src")

    def test_rejects_output_inside_source_tree(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, _ = make_bundle(root)
            with self.assertRaisesRegex(ValueError, "unsafe output directory"):
                prepare_site(journal, journal / "generated", root / "assets-src")

    def test_refuses_to_replace_unmarked_output(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, _ = make_bundle(root)
            output = root / "public"
            output.mkdir()
            important = output / "important.html"
            important.write_text("keep", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unmarked output"):
                prepare_site(journal, output, root / "assets-src")
            self.assertEqual(important.read_text(encoding="utf-8"), "keep")

    def test_site_url_must_be_https(self) -> None:
        with TemporaryDirectory() as temporary:
            mkdocs = Path(temporary) / "mkdocs.yml"
            mkdocs.write_text("site_name: x\nsite_url: http://example.test/ops/\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "https"):
                load_site_url(mkdocs)
            mkdocs.write_text('site_url: "https://example.test/ops/"\n', encoding="utf-8")
            self.assertEqual(load_site_url(mkdocs), "https://example.test/ops/")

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


class OriginalValidationTests(TestCase):
    def test_requires_metadata_and_retention_flag(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, bundle = make_bundle(root)
            originals = bundle / "originals"
            originals.mkdir()
            originals.joinpath("01-source.pdf").write_bytes(b"pdf")
            with self.assertRaisesRegex(ValueError, "require metadata"):
                validate_bundle_originals(bundle, journal)
            bundle.joinpath("metadata.json").write_text(
                json.dumps({"source": {"files": []}, "output": {"raw_attachments_saved": False}}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "must be true"):
                validate_bundle_originals(bundle, journal)

    def test_rejects_symlink_and_unsupported_extension(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, bundle = make_bundle(root)
            original = add_original(bundle, journal)
            target = bundle / "target.pdf"
            target.write_bytes(b"pdf")
            original.unlink()
            original.symlink_to(target)
            with self.assertRaisesRegex(ValueError, "regular files"):
                validate_bundle_originals(bundle, journal)

            original.unlink()
            original = bundle / "originals" / "01-source.exe"
            original.write_bytes(b"pdf")
            with self.assertRaisesRegex(ValueError, "unsupported original extension"):
                validate_bundle_originals(bundle, journal)

    def test_rejects_individual_and_bundle_size_limits(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, bundle = make_bundle(root)
            add_original(bundle, journal, data=b"pdf")
            with patch("scripts.prepare_site.MAX_ORIGINAL_BYTES", 2):
                with self.assertRaisesRegex(ValueError, "exceeds 20 MB"):
                    validate_bundle_originals(bundle, journal)
            with patch("scripts.prepare_site.MAX_BUNDLE_ORIGINAL_BYTES", 2):
                with self.assertRaisesRegex(ValueError, "exceed 100 MB"):
                    validate_bundle_originals(bundle, journal)

    def test_rejects_hash_size_and_missing_file_mismatches(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            journal, bundle = make_bundle(root)
            original = add_original(bundle, journal)
            metadata_path = bundle / "metadata.json"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            metadata["source"]["files"][0]["sha256"] = "0" * 64
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "metadata mismatch"):
                validate_bundle_originals(bundle, journal)

            metadata["source"]["files"][0]["sha256"] = hashlib.sha256(b"pdf").hexdigest()
            metadata["source"]["files"][0]["bytes"] = 99
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "metadata mismatch"):
                validate_bundle_originals(bundle, journal)

            metadata["source"]["files"][0]["bytes"] = 3
            metadata["source"]["files"].append({
                "repository_path": "journal/documents/2026/08/test-job-01234567/originals/missing.pdf",
                "bytes": 1,
                "sha256": "0" * 64,
            })
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "metadata references missing originals"):
                validate_bundle_originals(bundle, journal)

            metadata["source"]["files"] = []
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            self.assertTrue(original.is_file())
            with self.assertRaisesRegex(ValueError, "missing from metadata"):
                validate_bundle_originals(bundle, journal)
