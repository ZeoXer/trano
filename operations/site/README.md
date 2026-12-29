# Trano site

The site is generated from `operations/journal/` as static files. It is
self-hosted; `.github/workflows/test.yml` only tests that it builds.

## Local preview

```sh
uv run --project operations/app python operations/site/scripts/prepare_site.py \
  --source operations/journal --output operations/.work/site-src --site-assets operations/site/assets-src
uv run --project operations/app mkdocs serve -f operations/site/mkdocs.yml
```

## What the generator does

- Reads every `documents/**/index.md`. Required front matter: `title`, `date`
  (`YYYY-MM-DD`), and `category` (from `operations/config/categories.json`).
  Optional: `tags`, `summary`, `source`, `source_kind`, `draft`, `lifecycle`.
- `draft: true` notes are not built. `lifecycle.status: archived` notes stay
  reachable by direct link but leave every index and the search index.
- The list summary is `summary`, or the first prose paragraph when omitted.
- Posts are sorted by `date`, newest first. Indexes: home (latest posts,
  categories, tags), all posts by year, a month archive, categories, and tags.
- Source details shown under each post come from the bundle's `metadata.json`
  (source kind and URL, `source_notes`, conversion warnings). `metadata.json`
  itself is never copied to the site.
- `source.md` (the converted material before organizing) is published only
  when `show_source_pages` is `true` in `operations/config/site.json`, and is
  always excluded from search.
- Only `title` (escaped) and `search.exclude` reach MkDocs as front matter.
  Raw HTML in notes is escaped, and rendered output is rejected if it contains
  executable elements, event or style attributes, or non-http(s)/mailto links.
- Local image links must resolve to files inside the generated site, so a
  missing image fails the build before MkDocs runs.

Trusted pages under `operations/site/pages/` (such as `about/`) are copied
as-is. Site title and tagline for the home page are in
`operations/config/site.json`; the header title is `site_name` in `mkdocs.yml`.
