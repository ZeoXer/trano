# Trano

個人筆記庫，也是一個小型 blog。把對話、網頁、檔案或 Slack 討論交給 AI Agent，
它會先轉檔、再整理成一篇文章，並在本機 commit；你看過之後自己 push，GitHub Pages
就會自動更新網站。

```text
對話／網址／檔案／Slack ──「存進 trano」──▶ Agent 轉檔與整理 ──▶ 本機 commit ──你 push──▶ GitHub Pages
```

## 內容

| 路徑 | 用途 |
|---|---|
| `AGENTS.md`、`CLAUDE.md` | Agent 入口；`CLAUDE.md` 讓 Claude Code 讀到同一份指示 |
| `.agents/skills/save-to-trano/SKILL.md` | 收到「存進 trano」後要遵循的流程 |
| `operations/AGENT_POLICY.md` | Agent 的強制規範 |
| `operations/scripts/journal` | CLI 入口：`doctor` / `prepare` / `validate` / `publish` |
| `operations/app/` | 轉檔、驗證與本機 commit 程式（Python，uv） |
| `operations/config/` | 分類、可接受附件、筆記路徑、網站標題 |
| `operations/resources/` | 文章寫作規則與輸出模板 |
| `operations/site/` | MkDocs 網站與產生腳本 |
| `operations/journal/documents/` | 筆記本身，`YYYY/MM/<slug>/` 一篇一個資料夾 |
| `.github/workflows/pages.yml` | PR 跑測試；push 到 `main` 時測試、建站並部署 GitHub Pages |

## 存一篇筆記

在 Claude Code（或任何能在這個 repo 執行指令的 Agent）裡說：

```text
把剛剛討論的整理成筆記存進 trano
把 https://example.com/article 做成 trano 筆記
把這份 slides.pdf 整理到 trano
```

Agent 會依 `--kind`（`chat`、`web`、`file`、`slack`、`note`）準備素材，接著依序執行
`prepare`、寫 `organized.json`、`validate`、`publish`。`publish` 只會建立一個包含這篇筆記
的本機 commit，**不會 push**。

也可以手動執行：

```sh
operations/scripts/journal prepare --kind web --reference https://example.com/a --text-file page.md
# 編輯 operations/.work/agent-jobs/<job-id>/organized.json
operations/scripts/journal validate operations/.work/agent-jobs/<job-id>
operations/scripts/journal publish operations/.work/agent-jobs/<job-id>
git push
```

手寫的筆記直接放到 `operations/journal/documents/YYYY/MM/<slug>/index.md` 即可。只有
`title`、`date`、`category` 是必填欄位；加上 `draft: true` 就不會出現在網站上。

```markdown
---
title: "Git worktree 筆記"
date: "2026-11-14"
category: "note"
tags: ["git"]
summary: "用 worktree 同時開多個分支。"
---

開頭段落……
```

## 每篇筆記存了什麼

| 檔案 | 內容 | 會進網站嗎 |
|---|---|---|
| `index.md` | 文章本體 | 會 |
| `assets/` | 從簡報、文件抽出或縮過的圖片 | 會 |
| `source.md` | 整理前的轉換原文（對話、網頁文字等） | 預設不會，見 `operations/config/site.json` 的 `show_source_pages` |
| `metadata.json` | 來源類型與網址、原始附件的檔名、大小、SHA-256、轉換警告 | 不會，只用於顯示來源備註 |

**原始附件（PDF、PPTX 等）不會存進 repo，也不使用 Git LFS。** `metadata.json` 為每個原始
附件保留 `storage` 欄位，之後接上外部儲存時可以填入位置。

> **注意**：GitHub Pages 的免費方案需要 public repo，這時 `source.md` 和 `metadata.json` 雖然不會出現在
> 網站上，在 repo 裡仍然是公開的。整理對話或 Slack 討論時請留意內容是否適合公開。

## 本機開發

```sh
brew install uv
uv sync --project operations/app --extra dev --extra docs
operations/scripts/journal doctor

# 測試
uv run --project operations/app pytest operations/app/tests
PYTHONPATH=operations/site uv run --project operations/app pytest operations/site/tests

# 建站並預覽
uv run --project operations/app python operations/site/scripts/prepare_site.py \
  --source operations/journal --output operations/.work/site-src --site-assets operations/site/assets-src
uv run --project operations/app mkdocs serve -f operations/site/mkdocs.yml
```

## 部署設定

1. GitHub repo 的 **Settings → Pages → Build and deployment → Source** 選 **GitHub Actions**。
2. 確認 `operations/site/mkdocs.yml` 的 `site_url`、`repo_url`、`repo_name` 是你的 repo。
3. 網站標題與副標在 `operations/config/site.json`（首頁）和 `mkdocs.yml` 的 `site_name`（頁首）。
4. 分類在 `operations/config/categories.json`，「關於」頁在 `operations/site/pages/about/index.md`。
