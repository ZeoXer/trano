# Trano site

The site is generated from `operations/journal/` and published as this
repository's GitLab Pages site.

## Local verification

```sh
PYTHONDONTWRITEBYTECODE=1 operations/app/.venv/bin/python operations/site/scripts/prepare_site.py \
  --source operations/journal \
  --output operations/.work/site-src \
  --site-assets operations/site/assets-src
operations/app/.venv/bin/mkdocs build --strict -f operations/site/mkdocs.yml
```

## Reading and search

The homepage and all-content list always link to the organized summary. Existing
`index.md` and `source.md` URLs stay available. Optional `content` front matter:

```yaml
content:
  source_format: auto # PPT, PDF, 網頁, Markdown, Word, Slack 討論, 混合來源
  reading_mode: summary # all documents open the organized summary
  source_name: null
  source_url: null
  source_date: null
  author: null
  notice: null
```

Attachment names in `metadata.json` determine the format when `source_format`
is `auto`. Every format opens the organized summary. Legacy `reading_mode`
values (`auto`, `fulltext`, `note`) are accepted but treated as `summary`, so
existing bundles need no migration. When converted full text exists, both views
show a switch between the summary and full text.

Search includes both organized content and converted full text, with full-text
results labeled `轉換全文`. Results from the two views may appear separately in
this first version. Archived bundles and explicitly search-excluded main pages
exclude both views. Original binary attachments are not indexed. Source metadata
is rendered selectively and is never copied verbatim into the public site.

## Merge publication attribution

Pages collects first-publication facts from Git history before generating the
site; it needs no GitLab API access or token. The collector walks the
first-parent history of `HEAD` and reads the merge commits GitLab creates
(`Merge branch '<source>' into '<target branch>'`). An exact
`docs/operation-log-{job_id}` source branch identifies a publishing MR. For other
`docs/operation-log-*` branches, the merge must add the document's `index.md`;
later edits and management MRs do not replace attribution. Ambiguous matches
display `發布者未取得`.

The page shows the merge commit author name labeled `發布者` (GitLab usernames
are not available from Git) and the merge time in Asia/Taipei labeled `合併時間`.
The document creation date stays in the source and is not displayed. Lists sort
by merge time, and the month index uses the Asia/Taipei merge month. Missing
times display `合併時間未取得`, sort last, and have their own month-index group.
The JSON is a temporary build input under `operations/.work/`; original
documents and metadata are not changed.

This depends on MRs being merged with merge commits. If the project switches to
fast-forward or squash merges, new documents lose attribution. CI sets
`GIT_DEPTH: 0`; the collector refuses to run in a shallow clone because older
merges would be missing.

For a local preview from a checkout of the target branch:

```sh
PYTHONPATH=operations/site operations/app/.venv/bin/python -m scripts.collect_publication \
  --source operations/journal --output operations/.work/publications.json
operations/app/.venv/bin/python operations/site/scripts/prepare_site.py \
  --source operations/journal --output operations/.work/site-src \
  --site-assets operations/site/assets-src --publications operations/.work/publications.json
operations/app/.venv/bin/mkdocs serve -f operations/site/mkdocs.yml -a 127.0.0.1:8000
```

Without `--publications`, local builds use the explicit missing-attribution
placeholder. Tests build small Git repositories and need no network access.

## Archive and delete Merge Requests

The canonical Pages URL is `site_url` in `mkdocs.yml` (placeholder:
`https://pages.example.com/trano/`). If the site moves, add the new
`<site_url>manage/callback/` redirect URI to the GitLab OAuth application before
using archive or delete. Changing the repository does not update the OAuth
registration.


Management controls use GitLab OAuth Authorization Code with PKCE directly from
the static Pages site. No client secret, personal token, backend, or `.env` file
is stored in the repository.

Before enabling the controls:

1. Create a GitLab OAuth application for the group or a service owner, with:
   - **Trusted: unchecked** and **Confidential: unchecked**. GitLab 16.11 only
     skips the consent screen for trusted applications, or for confidential
     applications the user already authorized
     (`app/controllers/oauth/authorizations_controller.rb`). Both unchecked means
     every authorization shows a consent screen, which is the main protection
     described below.
   - A name that tells users when the screen is expected, for example
     `Trano 封存/刪除（只有你剛按下按鈕時才應該看到）`.
   - Redirect URI
     `<site_url>manage/callback/`, e.g. `https://pages.example.com/trano/manage/callback/`.
     The site builds this exact value from `site_url` in `mkdocs.yml` plus
     `oauth_callback_path`; keep them in sync.
   - The `api` scope only.
2. Copy only the Application ID to `operations/config/site_management.json` as
   `oauth_client_id`, then set `enabled` to `true` in the same Merge Request.
3. After deployment, verify:
   - Archive the same test document twice. GitLab must show the consent screen
     **both times**.
   - Run one archive and one delete against a test document, check the Merge
     Requests, then close them without merging.
   - Open `…/trano/manage/callback/?code=x&state=y` directly. The page must
     show the unexpected-authorization warning.

Archive requires Developer access and changes only the document lifecycle front
matter. The page remains available by direct URL but leaves normal indexes and
search. Delete requires Maintainer access and removes the whole document bundle
from the target branch. Both actions create a Merge Request for human review;
neither is automatically merged. Delete is not a purge: Git history and stored
Git objects remain subject to repository retention.

The browser keeps the PKCE verifier in `sessionStorage` and the access token only
in memory. It attempts to revoke the token after the operation. Protected branch
rules and Merge Request review remain the security boundary; the browser role
check is an early UX guard, not a replacement for GitLab authorization.

### Shared Pages origin

When the site is served from a group-level Pages domain, it shares that origin
with every project in the group that has Pages without a unique domain. Any page on that
origin can start an authorization with this application's client ID and read the
returned code, so PKCE alone does not protect the `api` token. GitLab OAuth cannot
limit that token to one project.

Mitigations in place:

- Every authorization requires the user to click Authorize on the consent screen
  (see the OAuth application settings above). GitLab sends
  `X-Frame-Options: SAMEORIGIN`, so the screen cannot be embedded on a Pages site.
- The OAuth callback is a standalone page (`pages/manage/callback/index.html`)
  that loads only this site's scripts. Its Content-Security-Policy allows network
  requests only to GitLab, and it sends no referrer. It removes the code from the
  address bar immediately.
- A callback that does not match an action started in the same tab shows a
  warning with a link to revoke the authorization in GitLab.
- The token is revoked after each operation; pages opened over `http` are
  redirected to `https` first.

Accepted residual risk: someone who can deploy Pages for another project on the
shared origin, or compromise that project's build, can show the consent screen
and get the `api` token of a user who clicks Authorize. Check which other
projects share the origin and recheck periodically: list the
group's projects, call `GET /projects/:id/pages` for each, and look for
`is_unique_domain_enabled: false` with at least one deployment. Enabling
Pages unique domain for this project, or moving the management page to a
dedicated origin, removes this risk.
