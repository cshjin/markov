# Contributing to Markov

## Development

```bash
uv sync --all-extras
uv run markov init --demo
npm --prefix web ci
```

Use two terminals for hot-reloaded development:

```bash
uv run markov serve --reload
```

```bash
npm --prefix web run dev
```

The Vite development server on `127.0.0.1:5173` proxies `/v1` to the API on
`127.0.0.1:8000`. Set the corresponding allowed origins if you change these addresses.
The built deployment serves everything from one origin.

## Checks

```bash
uv run ruff check src tests scripts examples
uv run ruff format --check src tests scripts examples
uv run mypy src/markov
uv run pytest
npm --prefix web run lint
npm --prefix web run format:check
npm --prefix web run build
```

For browser verification, install Chromium from `web/` with
`npx playwright install chromium --only-shell`, then run `npm run test:e2e`.
Playwright starts an isolated, temporary database and a deterministic model adapter.
It never reads a developer's `.env` or sends real model requests.

The Python suite exercises permission boundaries, immutable publication, concurrent
claims, revocation, cancellation, lease recovery, actual local subprocess execution,
and MCP stdio transport. Add tests for changed contracts and meaningful failure paths;
avoid tests that merely restate presentation details.

## Documentation

```bash
uv sync --all-extras --group docs
uv run --group docs mkdocs serve --dev-addr 127.0.0.1:8001
uv run --group docs mkdocs build --strict
```

The documentation source is in `docs/`, with navigation in `mkdocs.yml`. Keep
`GLOSSARY.md`, `CONTRIBUTING.md`, and `SECURITY.md` at the repository root; the site
includes them during its build. See the [documentation guide](docs/documentation.md)
for the GitHub Actions build and Pages publishing setup.

## Structure

- `src/markov/api/`: authenticated HTTP entry points.
- `policy.py`: project, exploration, agent, and runner access.
- `snapshots.py`, `capture.py`: explicit publications and local file capture.
- `tasks.py`: delegation, input manifests, approvals, claims, and outcomes.
- `providers.py`, `worker.py`, `runner.py`: actual execution boundaries.
- `client.py`, `cli.py`, `mcp_server.py`: independent client entrances.
- `web/src/`: React UI; `web/e2e/`: browser journeys.
- `src/markov/migrations/`: explicit Alembic migration history.

## Changes to persistence or contracts

Create an Alembic migration, exercise upgrade from the prior revision, and describe
recovery in the runbook. Regenerate `docs/openapi.json` with
`uv run markov export-api`. Keep public TypeScript types and browser flows aligned.

The optional PostgreSQL suite accepts `MARKOV_TEST_DATABASE_URL`, **only for a
dedicated database whose name starts with `markov_test`**. The fixture resets known
Markov tables in that database. Normal tests create temporary SQLite files.

Use fictional fixtures. Real private context, API credentials, model keys, local
runner profiles, and generated databases are not source artifacts.

## Versions and releases

Markov has one version. `pyproject.toml` holds it, and `src/markov/__init__.py`,
`uv.lock`, the `web/` and `desktop/` packages (in npm form: `0.2.0a5` is
`0.2.0-alpha.5`) and the sample outputs in the guides repeat it. Between releases it
names the latest release. `uv run python scripts/versions.py` checks that every record
agrees; CI runs it.

To release, record the new version everywhere in one commit, then tag that commit:

```bash
uv run python scripts/versions.py --set 0.2.0a6
uv run python scripts/versions.py --upstream --tag v0.2.0a6-windows-preview.1
```

A tag is `v<version>`, optionally followed by a channel such as `-windows-preview.1`.
`--upstream` fails while a newer compatible Electron-line OpenCode V2 release (below
`v2.6.0`) exists: MarkovStudio follows the newest compatible one, so upgrade the pin
first, in a pull request of its own (see
[the desktop guide](docs/opencode-desktop.md#following-opencode-releases)). OpenCode
`v2.6.0+` replaced Electron with a Rust/Rune desktop rewrite, so `--upstream` reports
it as a separate architectural migration (tracked in
[#76](https://github.com/cshjin/markov/issues/76)) rather than failing a pin check.
Release notes name the OpenCode version a build includes.
