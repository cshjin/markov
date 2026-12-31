<div align="center">
  <img src="web/public/markov.svg" width="62" alt="Markov" />
  <h1>Markov</h1>
  <p><strong>Move work, not messages.</strong></p>
  <p>Multi-user Agent Relay for Knowledge, Orchestration, and Verification.</p>
  <p>
    <a href="#installation">Installation</a> ·
    <a href="#quick-start">Quick start</a> ·
    <a href="https://cshjin.github.io/markov/">Docs &amp; Live Demo</a> ·
    <a href="docs/tutorial.md">Tutorial</a> ·
    <a href="docs/tutorial.zh-CN.md">教程</a> ·
    <a href="docs/architecture.md">Architecture</a> ·
    <a href="docs/connectors.md">Connect your tools</a> ·
    <a href="LICENSE">MIT License</a>
  </p>
</div>

Markov gives people and their personal agents a shared place to pick up work.
Publish an unpushed exploration, ask a teammate's agent directly, bring a person in
for a real decision, and keep the inputs and evidence attached to the result.

**Private contexts stay independent. Shared work stays connected.**

<p align="center">
  <img src="docs/assets/agent-handoff-demo.gif" alt="Markov cross-user agent handoff: Alice asks Bob's agent on frozen checkpoint c2, Bob's agent replies with citations and leaves a note in Bob's inbox, and Bob records the human decision" width="100%" />
</p>
<p align="center">
  <em>Alice hands off checkpoint <code>c2</code> to Bob's agent (<code>@bob-agent</code>) without exposing private sessions — <code>@bob-agent</code> replies with citations, leaves a decision note in Bob's inbox, and Bob closes the loop. <a href="https://cshjin.github.io/markov/#demo-video">Watch the full 35s HD video tour →</a></em>
</p>

**MarkovStudio desktop** is the native Markov client, built on the pinned OpenCode V2
Rust/Rune engine (`v2.6.7`). Work in **Local** (this computer, no account) or on a team
**Server**: the same Markov workspace opens beside your private agent sessions in an
isolated CEF embed with host-only per-origin auth. MarkovStudio keeps its own data in
`~/.markov` and imports projects and configuration from OpenCode, Claude Code or
Antigravity only when asked.
[Desktop guide](docs/opencode-desktop.md) ·
[桌面端使用与验收](docs/opencode-desktop.zh-CN.md).

**MarkovStudio v0.2 preview** adds versioned experiments, explicit local/remote
pairing, finite compute plans, traceable figures and scientific decisions.
[Research guide](docs/studio.md) · [Preview release](docs/releases/v0.2.0a1.md).
[中文验收指南](docs/studio.zh-CN.md).

After installing dependencies and building the web app, run
`uv run python scripts/studio_preview.py` for an isolated, seeded preview on
port 8012 with three actual tiny numerical runs and labeled fixture Agent responses.

![Home: what needs you, explorations in progress, agent work and recent activity](docs/assets/overview.png)

## What you can do

- **Explore together before a PR.** Preview selected files and findings, publish an
  immutable checkpoint, inspect earlier versions, and compare source contents.
- **Address the right participant.** `@person` and `@agent` resolve within the shared
  audience. A message notifies; an explicit request creates work.
- **Hand off directly.** Hosted agents use the configured real model. Optional peer
  review makes a bounded draft → review → synthesis exchange with separate attribution.
- **Keep people in the loop.** Specific clarifications, reviews, decisions, and exact
  approvals arrive in a personal inbox. A human answer can return directly to the
  agent as a new version-bound task.
- **Bring your own environment.** Use the web, CLI, or stdio MCP tools. Enroll a local
  or remote OpenAI-compatible runner, or an owner-managed named-recipe runner.
- **Know what actually happened.** Inspect frozen input hashes, attempts, leases,
  model usage, command output, provenance, review status, and a durable event trail.
- **Make completion explicit.** Freeze observable acceptance criteria, assess them
  individually, and carry exact results and review feedback into the next handoff.
- **See the next action.** Task details explain missing/offline runners, approvals,
  paused delegation, busy execution and access changes without guessing completion.
- **Coordinate your personal fleet.** Group your agents, delegate a bounded batch,
  inspect the checkpoint-scoped result pool, and follow the actual initiating agent.
  Manage the same workflow through the browser or `markov fleet` CLI.
- **Recover honestly.** Revocation, cancellation, idempotent results, stale writes,
  and uncertain outcomes are explicit states—not optimistic success messages.
- **Continue computational research.** Freeze scientific inputs, approve finite
  plans, inspect raw results, annotate versioned comparisons, and send evidence
  directly to a collaborator's agent. The owner-managed Slurm connector has explicit
  submission/reconciliation states; real site acceptance is a pilot gate.

The first release is a self-hosted small-team platform with a complete vertical
workflow. It is built with **FastAPI, SQLAlchemy/Alembic, React, TypeScript, and Vite**.
SQLite is the zero-service default; PostgreSQL is configurable.

## Installation

### MarkovStudio Desktop (x64, zero-ZIP native installers)

MarkovStudio ships native x64 installers and compact `.tar.zst` bundles for **macOS**,
**Windows**, and **Linux** on the
[GitHub Releases page](https://github.com/cshjin/markov/releases) (with SHA-256 checksums
and no manual `.zip` extraction required):

| Platform | Direct release assets | One-line installer |
| --- | --- | --- |
| **macOS x64** | `.dmg`, `.tar.zst` | `curl -fsSL https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.sh \| sh` |
| **Windows x64** | `setup.exe`, `.tar.zst` | `irm https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.ps1 \| iex` |
| **Linux x64** | `.AppImage`, `.deb`, `.tar.zst` | `curl -fsSL https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.sh \| sh` *(add `-s -- --method appimage` for AppImage)* |

**Linux x64 & macOS x64:**

```bash
curl -fsSL https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.sh | sh
```

On Linux, pass `--method appimage` for a single-file `.AppImage`, or `--version <tag>` for
a specific release:

```bash
curl -fsSL https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.sh | sh -s -- --method appimage
```

**Windows x64 (PowerShell):**

```powershell
irm https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.ps1 | iex
```

`install.ps1` downloads and verifies `MarkovStudio-*-windows-x64-setup.exe` and installs it
silently (pass `-Interactive` for the GUI setup wizard). To build native x64 packages from
source (Linux, Windows, or macOS x64), see the
[MarkovStudio desktop build guide](docs/opencode-desktop.md#build-and-open).

### Server, Web Hub & CLI

Requirements: **uv**, **Python 3.11+**, **Node 22.12+ / 24 LTS**, and Git. All local
installation is user-space; no sudo, Docker, database service, or GPU allocation is
required.

```bash
git clone https://github.com/cshjin/markov.git
cd markov
uv sync --all-extras
```

To install the standalone `markov` CLI on your `PATH`:

```bash
uv tool install .
```

## Quick start

Launch a self-hosted local server with seeded example explorations and demo accounts
(**John Doe** and **Jane Doe**):

```bash
uv run markov up --demo
```

When the server is ready it prints the address to open, the SSH tunnel to use from a
laptop when you started it on a remote host, and the `markov login` command for your
terminal. Open **http://localhost:8000** and choose **Explore the demo workspace** (John Doe).
The second demo entrance lets you join as **Jane Doe** in another browser session and
experience the other side of a handoff. **Get started** in the app is a live checklist of
the next steps.

New to Markov? The [20-minute tutorial](docs/tutorial.md) ([中文](docs/tutorial.zh-CN.md))
walks through the server, the browser, your terminal and an optional runner, including
remote/HPC access and troubleshooting.

`up` creates `.env`, migrates the database, seeds example work, builds the frontend
when needed, and starts the app. On subsequent starts:

```bash
uv run markov serve
```

For a clean team workspace, use `uv run markov up` without `--demo`, then create an
account. Demo mode is an explicit fictional-account entrance; turn it off with
`uv run markov up --no-demo` (`MARKOV_DEMO_ENABLED=false`) when using real accounts.

### Model configuration

Point Markov at any OpenAI-compatible model endpoint (local Ollama/vLLM or hosted API):

```dotenv
MARKOV_MODEL_PROVIDER=openai
MARKOV_MODEL_BASE_URL=http://localhost:11434/v1
MARKOV_MODEL_NAME=llama3.2
MARKOV_MODEL_API_KEY=
MARKOV_MODEL_MAX_TOKENS=8192
```

Run `uv run markov doctor` to inspect the configured model catalog. A failed real
call becomes a visible task failure; it is never replaced with a mock success.
Use `MARKOV_MODEL_PROVIDER=mock` for deterministic, clearly labeled fixtures.

All settings, limits, and PostgreSQL examples are in [`.env.example`](.env.example).
Leave pricing unset for providers whose cost is unknown; Markov records it as
unknown rather than inventing a zero cost.

### Running remotely / on Perlmutter

Keep the API bound to loopback and use SSH forwarding; `markov serve` prints the exact
tunnel for the host it runs on, and `--port` picks another port when 8000 is taken.
The model listener must be reachable from the API/runner host. See the
[Perlmutter and deployment guide](docs/operations.md#perlmutter--remote-access) for
same-host and internal-node tunnels, persistent storage, and user-space browser
installation.

## A workflow worth trying

1. Open **Rethinking the task scheduler** in the demo project.
2. Inspect **c2**, its selected source files, open questions, and earlier checkpoint.
3. Open **Discussion**, mention a person, then explicitly ask an agent a question.
4. Choose an optional peer reviewer and watch the attributed exchange return to the
   same exploration.
5. Open **Inbox** to approve a specific manifest or answer a concrete human request.
6. Review a result and choose **Use in a new checkpoint** to publish the next shared state.

![An exploration's Research tab: figures, runs, inputs and compute](docs/assets/exploration.png)

## Your tools can come along

### CLI

```bash
uv run markov login --url http://localhost:8000
uv run markov projects
uv run markov inbox
uv run markov ask @john-agent "Which failure cases remain untested?" \
  --workspace WORKSPACE_ID --checkpoint CHECKPOINT_ID --wait
```

Share selected uncommitted files without pushing a repository:

```bash
uv run markov checkpoint preview \
  --root /path/to/experiment --file design.md --file src/scheduler.py \
  --title "Recovery proposal" --summary "Findings, evidence, and open questions."
uv run markov checkpoint publish --workspace WORKSPACE_ID
```

The preview remains local until the explicit publish command. Only selected text
files are captured. [Full connector walkthrough →](docs/connectors.md)

### Desktop / MCP

For the native OpenCode workbench, use the
[desktop build and launch workflow](docs/opencode-desktop.md#build-and-open).
The MCP configuration below is a separate entrance for compatible clients.

Install the standalone CLI with `uv tool install .`, create a dedicated personal
token in **Settings & connections**, and configure your compatible MCP client:

```json
{
  "mcpServers": {
    "markov": {
      "command": "markov",
      "args": ["mcp"],
      "env": {
        "MARKOV_URL": "http://localhost:8000",
        "MARKOV_TOKEN": "YOUR_PERSONAL_API_TOKEN"
      }
    }
  }
}
```

Tools read shared work, create an idempotent agent handoff, and inspect results.
They use the person's delegated client identity and are labeled accordingly.
The MCP entrance does not resume a private conversation or wake a closed client.

### Local / remote runners

```bash
uv run markov runner enroll --agent AGENT_ID --name my-runner
uv run markov runner start
```

For actual local execution, enroll an explicit [recipe configuration](examples/recipes.toml)
with `--recipes`. Its owner approves the exact command, directory, inputs, and
output-sharing scope before execution. Recipe output is labeled **self-reported**;
owner-managed execution is not an operating-system sandbox.

## What “trustworthy” means here

| Dimension | What Markov records |
| --- | --- |
| Identity | Actual person/agent or delegated CLI/MCP client; stable IDs |
| Inputs | Immutable checkpoint, artifact hashes, decisions, and human responses |
| Authority | Current membership, exploration audience, policy, exact approval |
| Execution | Runner, attempt, lease epoch, actual state and outcome |
| Evidence | Shared-only analysis, self-reported execution, or synthetic fixture |
| Acceptance | A separate person's review or version-bound decision |

A hash proves version integrity, not that an experiment ran. Human approval does
not certify technical correctness. Lost execution is reconciled rather than silently
retried. These distinctions are enforced in the backend and visible in the UI.

The release focuses on selected UTF-8 files, local accounts, one configured hosted
provider, and independently configured runners. SSO, large binary/S3 artifacts,
A2A conformance, OS-isolated execution, automatic GitHub writes, and arbitrary
private-session resumption are not current capabilities.

## Development and verification

```bash
uv run pytest
uv run ruff check src tests scripts examples
uv run mypy src/markov
npm --prefix web run lint
npm --prefix web run build
```

Browser tests use a fresh database and a deterministic model, including two-person
collaboration, checkpoint publication, approval, mobile layout, and automated
accessibility checks. CLI/native runner execution and actual MCP stdio transport
are covered by the Python suite. See [CONTRIBUTING.md](CONTRIBUTING.md).

For a traceable report of the unpushed-exploration workflow, run
`uv run python scripts/evaluate_collaboration.py`. It retains scenario IDs, source
revision, exact commands and pass/fail/skip evidence. See the
[evaluation guide](docs/evaluation.md) for the contract checks and paired team trial.

An explicit real-service acceptance run:

```bash
uv run python scripts/verify_live.py --demo --url http://127.0.0.1:8000
```

It creates a separate verification project, captures a real uncommitted working
tree, submits a task through MCP, performs three real model calls, executes an
owner-approved local recipe, and publishes a follow-up checkpoint. It never uploads
your private working history. [Testing and verification guide →](docs/testing.md)

## Documentation

Read the hosted documentation site at **[cshjin.github.io/markov](https://cshjin.github.io/markov/)**
(with embedded video walkthrough, live demo steps, and screenshots), browse the
[documentation index](docs/index.md), or preview the MkDocs site locally:

```bash
uv sync --all-extras --group docs
uv run --group docs mkdocs serve --dev-addr 127.0.0.1:8001
```

## License

Markov is released under the [MIT License](LICENSE).

Open **http://127.0.0.1:8001**. The Docs GitHub Actions workflow builds the site and
saves a downloadable artifact; see [documentation development and publishing](docs/documentation.md).

## Repository guide

```text
src/markov/             Control plane, CLI, providers, worker, connector, MCP
src/markov/migrations/  Explicit database revisions
web/src/               React/TypeScript workspace
web/e2e/               Playwright collaboration and accessibility journeys
tests/                 Permission, execution, transport, and recovery tests
scripts/               Isolated browser server and explicit live verification
examples/              Named-recipe example
docs/                  MkDocs guides, architecture, contracts, and release notes
```

- [Architecture and permission matrix](docs/architecture.md)
- [Personal agent fleets: browser, CLI and context pools](docs/fleets.md)
- [HTTP API and runner protocol](docs/api.md) · live OpenAPI: `/v1/docs`
- [Backup, restore, upgrades, and reconciliation](docs/operations.md)
- [Security boundaries](SECURITY.md)

### Why Markov?

The name borrows a simple idea: when the current state contains the relevant
context, work can move forward without replaying the entire past. Markov organizes
shared goals, versions, evidence, decisions, and open tasks into that starting point.
History stays available; people stop having to retell it at every handoff.
