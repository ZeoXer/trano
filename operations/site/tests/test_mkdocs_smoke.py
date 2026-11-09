import subprocess
import sys
import json
from pathlib import Path

import yaml

from scripts.prepare_site import prepare_site


def test_prepared_journal_builds_with_strict_mkdocs(tmp_path):
    site_root = Path(__file__).resolve().parents[1]
    journal = tmp_path / "journal"
    bundle = journal / "documents" / "2026" / "08" / "smoke"
    bundle.mkdir(parents=True)
    bundle.joinpath("index.md").write_text(
        """---
title: "Smoke test"
date: "2026-08-25"
category: "report"
tags: ["smoke"]
job_id: "fedcba9876543210fedcba9876543210"
---

## 摘要

Strict build smoke test.

![diagram](assets/diagram.png)
""",
        encoding="utf-8",
    )
    asset = bundle / "assets" / "diagram.png"
    asset.parent.mkdir()
    asset.write_bytes(b"png")
    bundle.joinpath("source.md").write_text('---\ntitle: Source\nsearch:\n  exclude: true\n---\n\n## Extraction detail\n\nFulltextOnlyNeedle\n')
    archived = journal / "documents/2026/08/archived"
    archived.mkdir()
    archived.joinpath("index.md").write_text('---\ntitle: Archived\ndate: "2026-08-25"\ncategory: report\ntags: []\njob_id: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\nlifecycle:\n  status: archived\n---\n\nArchivedSummaryNeedle\n')
    archived.joinpath("source.md").write_text('---\ntitle: Archived source\n---\n\nArchivedFulltextNeedle\n')
    docs_dir = tmp_path / "site-src"
    publication_file = tmp_path / "publications.json"
    publication_file.write_text(json.dumps({"fedcba9876543210fedcba9876543210": {
        "name": "Alice Chen", "merged_at": "2026-10-12T06:14:49Z",
    }}))
    prepare_site(journal, docs_dir, site_root / "assets-src", publication_file)

    config = yaml.safe_load((site_root / "mkdocs.yml").read_text(encoding="utf-8"))
    config["docs_dir"] = str(docs_dir)
    config["site_dir"] = str(tmp_path / "site-output")
    config_file = tmp_path / "mkdocs.yml"
    config_file.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")

    subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--strict", "-f", str(config_file)],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    assert (tmp_path / "site-output" / "index.html").is_file()
    assert (tmp_path / "site-output" / "documents" / "2026" / "08" / "smoke" / "index.html").is_file()
    detail = (tmp_path / "site-output/documents/2026/08/smoke/index.html").read_text()
    assert "Alice Chen" in detail
    assert "2026-10-12 14:14:49" in detail
    assert "合併時間" in detail
    assert "發布日期" not in detail
    assert "發布時間" not in detail
    assert "收錄日期" not in detail
    assert 'href="https://gitlab.example.com/team/project/-/merge_requests/10"' not in detail
    assert "查看發布 MR" not in detail
    search = json.loads((tmp_path / "site-output/search/search_index.json").read_text())
    matches = [row for row in search["docs"] if "FulltextOnlyNeedle" in row["text"]]
    assert any(row["location"].endswith("source/#extraction-detail") for row in matches)
    assert any("轉換全文" in row["title"].replace("\u200b", "") for row in search["docs"] if row["location"].endswith("smoke/source/"))
    assert not any("ArchivedFulltextNeedle" in row["text"] or "ArchivedSummaryNeedle" in row["text"] for row in search["docs"])
