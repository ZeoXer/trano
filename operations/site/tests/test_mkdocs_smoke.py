import json
import subprocess
import sys
from pathlib import Path

import yaml

from scripts.prepare_site import prepare_site


def test_prepared_journal_builds_with_strict_mkdocs(tmp_path):
    site_root = Path(__file__).resolve().parents[1]
    journal = tmp_path / "journal"
    bundle = journal / "documents" / "2026" / "11" / "smoke"
    bundle.mkdir(parents=True)
    bundle.joinpath("index.md").write_text(
        """---
title: "Smoke test (Ring)"
date: "2026-11-14"
category: "note"
tags: ["smoke", "c++"]
summary: "Strict build smoke test."
source: "https://example.com/smoke"
source_kind: "web"
---

ArticleBodyNeedle 開頭段落，$a<b$。

## 圖片

![diagram](assets/diagram.png)

!!! tip "提示"
    Admonitions render.
""",
        encoding="utf-8",
    )
    asset = bundle / "assets" / "diagram.png"
    asset.parent.mkdir()
    asset.write_bytes(b"png")
    bundle.joinpath("source.md").write_text("---\ntitle: Source\n---\n\nRawSourceNeedle\n", encoding="utf-8")
    archived = journal / "documents/2026/11/archived"
    archived.mkdir()
    archived.joinpath("index.md").write_text(
        '---\ntitle: Archived\ndate: "2026-11-01"\ncategory: note\ntags: []\nlifecycle:\n  status: archived\n---\n\nArchivedBodyNeedle\n'
    )
    docs_dir = tmp_path / "site-src"
    prepare_site(journal, docs_dir, site_root / "assets-src")

    config = yaml.safe_load((site_root / "mkdocs.yml").read_text(encoding="utf-8"))
    config["docs_dir"] = str(docs_dir)
    config["site_dir"] = str(tmp_path / "site-output")
    config_file = tmp_path / "mkdocs.yml"
    config_file.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--strict", "-f", str(config_file)],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    assert result.returncode == 0, result.stdout
    output = tmp_path / "site-output"
    for page in ("index.html", "documents/index.html", "archive/index.html", "categories/index.html",
                 "tags/index.html", "about/index.html", "documents/2026/11/smoke/index.html"):
        assert (output / page).is_file(), page
    detail = (output / "documents/2026/11/smoke/index.html").read_text(encoding="utf-8")
    assert "ArticleBodyNeedle" in detail
    assert 'href="../../../../tags/#c"' in detail
    assert "example.com" in detail
    assert r"\(a\lt b\)" in detail
    assert "arithmatex" not in detail.split("</h1>")[0].split("<h1")[1]
    tags = (output / "tags/index.html").read_text(encoding="utf-8")
    assert 'id="c"' in tags
    assert not (output / "documents/2026/11/smoke/source/index.html").exists()
    assert not (output / "manage").exists()
    search = json.loads((output / "search/search_index.json").read_text(encoding="utf-8"))
    text = json.dumps(search, ensure_ascii=False)
    assert "ArticleBodyNeedle" in text
    assert "RawSourceNeedle" not in text
    assert "ArchivedBodyNeedle" not in text
