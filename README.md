# Trano

把 Slack thread 與附件整理成文件，經 Merge Request 人工審核後發布到 GitLab Pages 的工具。

這個 repo 只包含程式碼（CLI、站台、設定、Agent skill 與 policy），不含任何已發布文件；
`operations/journal/documents/` 為空。文件內容由部署所在的 GitLab 內容 repo 保存，站台從該
repo 的 merge commit 讀取每篇文件的首次發布人與時間。

## 內容

| 路徑 | 用途 |
|---|---|
| `.agents/skills/capture-operation-journal/SKILL.md` | Agent 收到 Slack 指令後要遵循的流程 |
| `operations/AGENT_POLICY.md` | Agent 的強制規範 |
| `operations/scripts/journal` | CLI 入口：`doctor` / `prepare` / `validate` / `publish` |
| `operations/app/` | 轉檔、整理驗證與發布程式（Python，uv） |
| `operations/config/`、`operations/resources/` | 分類、上傳政策、發布設定、整理規則 |
| `operations/site/` | MkDocs 站台與產生腳本 |
| `operations/journal/documents/` | 已發布文件 |
| `.gitlab-ci.yml` | MR／master 跑測試，master 建置 Pages |

## 本機執行

```sh
brew install uv
uv sync --project operations/app --extra dev --extra docs
operations/scripts/journal doctor

# 測試
uv run --project operations/app pytest operations/app/tests
PYTHONPATH=operations/site uv run --project operations/app pytest operations/site/tests

# 建站（輸出到 public/）
PYTHONPATH=operations/site uv run --project operations/app python -m scripts.collect_publication \
  --source operations/journal --output operations/.work/publications.json
uv run --project operations/app python operations/site/scripts/prepare_site.py \
  --source operations/journal --output operations/.work/site-src \
  --site-assets operations/site/assets-src --publications operations/.work/publications.json
uv run --project operations/app mkdocs build --strict -f operations/site/mkdocs.yml -d public
```

## 讓 Agent 從 Slack 使用

Slack 的接收由 Agent 主機（例如在 Slack 上提供 bot 的 agent runtime）負責。Agent 在這個 repo 的
checkout 根目錄依 `AGENTS.md` → skill → `AGENT_POLICY.md` 執行；需要 `git`、`glab`
與對此 repo 開分支、建 MR 的權限。

## 部署前要設定的值

repo 內的網址與專案資訊都是占位值（`gitlab.example.com`、`pages.example.com`、`group/trano`），
部署前換成實際環境：

| 檔案 | 欄位 | 填入 |
|---|---|---|
| `operations/config/site_management.json` | `gitlab_base_url` | GitLab 網址（必須是 https） |
| | `project_id`、`project_path` | 內容 repo 的 GitLab project id 與路徑 |
| | `oauth_client_id` | GitLab OAuth application 的 Application ID；留空則關閉站台的封存／刪除功能 |
| `operations/site/mkdocs.yml` | `site_url` | 站台的 Pages 網址（結尾要有 `/`） |
| | `repo_url`、`repo_name` | 內容 repo 的網址與路徑 |
| `.gitlab-ci.yml` | `default.tags` | 需要指定 runner 時加上 runner tag |

OAuth application 的設定方式（scope、callback、Trusted／Confidential）見
`operations/site/README.md` 的 “Archive and delete Merge Requests”。

## 部署注意事項

- 內容 repo 的 merge method 必須是 `merge`（不可 squash／fast-forward），站台建置需要完整歷史
  （CI 設 `GIT_DEPTH: 0`）。
- Agent 主機需要 `git`、`glab`，以及對內容 repo 開分支、建 MR 的權限；`glab` 要先登入對應的
  GitLab host。
