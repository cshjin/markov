# Testing and verification

Markov uses deterministic tests for routine development and an explicit real-service
check for model and runner integration. A passing execution, evidence provenance,
and a person's acceptance are distinct outcomes.

## Automated checks

From the repository root:

```bash
uv sync --all-extras
uv run pytest
uv run ruff check src tests scripts examples
uv run ruff format --check src tests scripts examples
uv run mypy src/markov
npm --prefix web ci
npm --prefix web run lint
npm --prefix web run format:check
npm --prefix web run build
```

The Python suite uses temporary databases and a deterministic model adapter. It
exercises permissions, immutable publications, version checks, claims and leases,
cancellation and reconciliation, CLI/runner execution, and actual MCP stdio
transport. The optional PostgreSQL contract uses a dedicated test database; see
the [contributing guide](contributing.md#changes-to-persistence-or-contracts).

Fleet regression coverage is in `tests/test_fleet.py` and
`tests/test_fleet_migration.py`. It exercises restricted-audience aggregation,
actual pool-consuming claims, source integrity, omissions, effective policies,
pause/cancellation/archive boundaries, batch idempotency, and lease-scoped child
observation. Concurrent membership, budget, and opposing-delegation tests run
against both SQLite and the PostgreSQL contract database. The migration test loads
API-created history into a separate revision-0001 SQLite database and checks upgrade,
downgrade, preserved contents, and foreign keys with enforcement enabled.

`tests/test_fleet_cli.py` exercises the real CLI-to-HTTP path for lifecycle, policy
versions, fan-out/replay, automatic pool reuse, recipe approvals and current access.
Fleet detail/export tests check initiating-agent attribution and scoped metadata;
the backup regression restores membership, pool publications and frozen manifests.
The browser Fleet journey covers member/policy management, receipt-based fan-out,
pool omissions, unconfirmed delivery retries, audience revocation and mobile access.

## Browser tests

From `web/`:

```bash
npx playwright install chromium --only-shell
npm run test:e2e
```

Playwright starts an isolated server and database with a deterministic model. It
does not read a developer's `.env` or send real model requests. The browser journeys
cover collaboration, checkpoint publication, approvals, search, source comparisons,
downloads, mobile layouts, and automated accessibility checks.

The task handoff journey also exercises criterion-level acceptance, retained review
notes, versioned follow-up references, queued work guidance and nullable evidence.

The Studio journey checks cross-user graph-to-agent handoff, semantic selection,
private filtering without computation, scientific definition publication, mobile
layout, accessibility and offline writes that require an explicit online retry.

## Research integration and recovery

`tests/test_studio_*.py` exercises definitions, scoped references, working-copy
authority, result dimensions, budget races, figure provenance, loss/retry/cancellation,
genuine HTTP and MCP transport, SSE revocation, schema upgrade and backup restoration.
The numerical adapter really executes a bounded analytic example. Slurm uses a
deterministic command fixture.

```bash
uv run python scripts/studio_preview.py --verify-only \
  --report .markov/verification/studio/scenario.json
uv run --with pgserver python scripts/verify_postgres.py
```

The optional `pgserver` command downloads a user-space PostgreSQL binary, starts a
disposable local database named `markov_test_studio`, runs the suite, then stops and
removes it. It is a test-only dependency. No deployment database is used. The CI
PostgreSQL service remains an alternative.

## Native desktop contracts

The [MarkovStudio desktop guide](opencode-desktop.md#verification-and-acceptance)
describes source preparation and the native verification commands. `desktop/test/`
checks the typed IPC boundary against real personal/team HTTP services. It covers
explicit publication, mention/request separation, the persisted Local/Server location
and server runtimes, native-session links, window-scoped evidence attachments,
sign-out/sign-in identity preservation, server removal and continued Local use after a
server outage. `tests/test_desktop_prepare.py` covers the downstream overlay: anchored
edits, pinned rebrand counts and locked whole-file replacements.

`desktop/scripts/verify-runtime.mjs` runs a real isolated OpenCode 2.4.2 service with a
controlled local model. It checks private-session isolation, two-person/Agent
attribution, cancellation, lease uncertainty, lost result delivery before/after commit,
and retained outbox payloads after a memory-only restart. It does not evaluate model
quality or independently verify science.

`npm --prefix desktop test` also covers the MarkovStudio home and its migration from the
previous profile, the host shell environment sanitizer, and the import scanner and writer
(14 tests): a custom `OPENCODE_DB`, Antigravity's real `conversation_summaries.db`,
fallbacks, temporary-copy cleanup, Windows path identity and the target configuration. Only
project names, folders and an OpenCode configuration are read, and one directory is offered
once across sources.

`desktop/scripts/smoke-desktop.mjs` runs with a fresh `MARKOV_HOME`, asserts that the app
profile, engine service registration and engine database are under it, that the shell
OpenCode variables are not adopted and that `opencode://` is not claimed, then checks the
MarkovStudio window, status bar and About page and drives the embedded Local workspace
through a session link, selected publication, an evidence attachment, the capability
directory and agent analysis on this computer. On headless Linux it uses Xvfb. Packaged
production builds cannot be driven, because their Electron fuses turn off the inspector and
remote debugging; with `MARKOV_DESKTOP_EXECUTABLE` set, `smoke-packaged.mjs` checks the
package's resources and pinned engine, launches it, and waits for its engine to start under
the fresh `MARKOV_HOME`. Both harnesses isolate HOME, XDG paths, the native database and
service registration. They stop only their owned fixture processes.

## Traceable collaboration evaluation

```bash
uv run python scripts/evaluate_collaboration.py
```

This runs four named contract scenarios with fictional users and a deterministic
model. Real Git capture, local HTTP/MCP transports and recipe subprocesses are
exercised. The command writes JSON, JUnit and logs under `.markov/evaluations/` and
returns nonzero if a scenario fails, skips checks, runs no tests or cannot report.
It isolates the test configuration from developer `.env` and `MARKOV_*` settings.

See [Collaboration evaluation](evaluation.md) for requirement mappings, the report
contract, comparison protocol and paired human trial. The Linux Python CI job
retains a `collaboration-contracts` artifact. Test timings measure the harness;
human coordination savings and real-model quality require separate observations.

## Real-service verification

Start a configured Markov instance with demo mode enabled, then run:

```bash
uv run python scripts/verify_live.py --demo --url http://127.0.0.1:8000
```

This command creates a separate verification project with fictional source files.
It captures selected uncommitted contents through the CLI, requests work through
MCP, makes real model calls, executes an owner-approved local recipe, and publishes
a follow-up checkpoint. It writes a local report under `.markov/verification/`.
It requires a reachable model endpoint; usage follows that endpoint's pricing.

Evaluate the recorded model calls, command exit code, input hashes, and evidence
labels separately. Hosted peer review is a role-separated exchange, and named
recipe output is self-reported execution evidence.

## Continuous integration

The [CI workflow](https://github.com/cshjin/markov/actions/workflows/ci.yml) runs
Python checks on Linux, macOS, and Windows, a PostgreSQL contract job, and browser
tests on Linux. It uses deterministic model fixtures.

Run the workflow on a candidate branch from **Actions → CI → Run workflow**, or
use `gh workflow run ci.yml --ref BRANCH`. Each Python platform job retains its
JUnit report as `python-contracts-Linux`, `python-contracts-macOS`, or
`python-contracts-Windows`; the PostgreSQL job retains `postgres-contracts`.
Reports are available for 14 days. Record the run URL and source revision when
using these results as compatibility evidence. These jobs exercise the CLI and
connectors; packaged desktop interaction has its own
[native verification](opencode-desktop.md#verification-and-acceptance).

The [Docs workflow](https://github.com/cshjin/markov/actions/workflows/docs.yml)
builds the documentation in strict mode and saves the generated site. See
[Documentation site](documentation.md) for local preview and publishing.
