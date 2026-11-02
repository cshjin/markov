# Documentation site

The site uses MkDocs with the Material theme. Markdown lives in `docs/`, navigation
and rendering settings in `mkdocs.yml`, and the build dependencies in the `docs`
dependency group in `pyproject.toml`. Versions are resolved in `uv.lock`.

## Local preview

From the repository root:

```bash
uv sync --all-extras --group docs
uv run --group docs mkdocs serve --dev-addr 127.0.0.1:8001
```

Open **http://127.0.0.1:8001**. Port 8001 lets the documentation preview run beside
the Markov application on port 8000. MkDocs reloads when documentation changes.

To run the same isolated documentation build as CI:

```bash
uv run --only-group docs mkdocs build --strict
```

The generated site is written to `site/`. Navigation omissions, broken local links,
and missing heading anchors fail the strict build.

## Editing pages

- Add or update Markdown in `docs/` and list new pages in `mkdocs.yml`.
- Use relative Markdown links for site pages and full repository URLs for source
  files outside the site, such as `.env.example` and recipe examples.
- Keep image assets in `docs/assets/` and provide descriptive alternative text.
- Run the strict build before submitting documentation changes.

`scripts/generate_docs.py` includes the root `GLOSSARY.md`, `CONTRIBUTING.md`, and
`SECURITY.md` as site pages and reuses the web application's logo. Edit those source
files directly; the build generates their site copies and points edit links back
to the originals. Root-document links beginning with `docs/` are made site-relative.

## GitHub Actions

[`.github/workflows/docs.yml`](https://github.com/cshjin/markov/blob/main/.github/workflows/docs.yml)
runs on documentation-related pull requests, pushes to `main`, and manual dispatch.
It installs the locked docs dependency group, runs `mkdocs build --strict`, and
uploads a `docs-site` artifact retained for 14 days.

Download and extract that artifact from a successful run. To preview it locally
with working directory-style URLs, run this from the repository root, replacing
the directory with the extracted artifact path:

```bash
uv run --only-group docs python -m http.server 8001 --bind 127.0.0.1 --directory /path/to/docs-site
```

## Enable GitHub Pages

Publishing is opt-in; the build and downloadable artifact work without Pages.
When Pages is available for the repository:

1. Open **Settings → Pages** and choose **GitHub Actions** as the build source.
2. Under **Settings → Secrets and variables → Actions → Variables**, create the
   repository variable `DOCS_PUBLISH` with the value `true`.
3. Run the **Docs** workflow manually on `main`, or push a documentation change to
   `main`.

The deploy job uses the `github-pages` environment and the workflow's built-in
token with `pages: write` and `id-token: write`. No personal access token is needed.
Pull requests only build the documentation. The configured site URL is
`https://cshjin.github.io/markov/`; update `site_url` in `mkdocs.yml` when changing
the hosting URL.
