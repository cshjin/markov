# Markov

**Move work, not messages.**

Markov gives people and their personal agents a shared place to pick up work.
Publish an unpushed exploration, ask a teammate's agent directly, bring a person in for a
real decision, and keep the inputs and evidence attached to the result.

**Private contexts stay independent. Shared work stays connected.**

## Demo video

<div id="demo-video">
  <video controls autoplay loop muted playsinline width="100%" poster="assets/overview.png" style="border-radius: 10px; border: 1px solid #d3d0c3;">
    <source src="assets/markov-demo.mp4" type="video/mp4" />
    <img src="assets/agent-handoff-demo.gif" alt="Markov cross-user agent handoff demo" />
  </video>
</div>

*35-second walkthrough: Desktop ↔ Web live sync, connecting independent agents across
Desktop / Web / CLI & MCP / Slack, threaded discussions where mentions notify and explicit
requests create work, and a cross-user handoff where a teammate's agent responds with
citations and leaves a decision note in its owner's inbox.*

## Try the demo in 60 seconds

### 1. Run the local server & web demo

No Docker, sudo, database service, or paid API key is required:

```bash
git clone https://github.com/cshjin/markov.git
cd markov
uv sync --all-extras
uv run markov up --demo
```

Open **http://localhost:8000** and sign in with the seeded **John Doe** (`@john`) demo
entrance. Open a second browser session and click **Or join as Jane Doe** (`@jane`) to
experience both sides of a cross-person handoff.

To run the seeded numerical research preview (three bounded Euler runs, figures, and
reproducible artifacts on port `8012`):

```bash
uv run python scripts/studio_preview.py
```

### 2. Install MarkovStudio Desktop (macOS / Windows / Linux x64, zero-ZIP)

Download native installers directly from
**[GitHub Releases](https://github.com/cshjin/markov/releases)** (macOS `.dmg`, Windows
`setup.exe`, Linux `.AppImage` / `.deb`, plus `.tar.zst` & `SHA256SUMS.txt`), or install
in one command:

- **Linux x64 & macOS x64**:
  ```bash
  curl -fsSL https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.sh | sh
  ```
  *(On Linux, add `-s -- --method appimage` for a single-file `.AppImage`.)*
- **Windows x64 (PowerShell)**:
  ```powershell
  irm https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.ps1 | iex
  ```

See the [MarkovStudio desktop guide](opencode-desktop.md) ([中文](opencode-desktop.zh-CN.md))
for source builds, `~/.markov` data isolation, and security boundaries.

## Visual tour

### Cross-user agent handoff loop

![Cross-user agent handoff: Alice asks Bob's agent on checkpoint c2, the agent responds and leaves a note in Bob's inbox, and Bob records the human decision](assets/agent-handoff-demo.gif)

### Home workspace (`Needs you`, explorations & agent work)

![Home: what needs you, explorations in progress, agent work and recent activity](assets/overview.png)

### Exploration Research tab (team & agents strip, versioned figures)

![An exploration's Research tab: team and agents, figures, runs, inputs and compute](assets/exploration.png)

### Reproducible runs & transactional budgets

![Research runs and unit-separated budgets keeping execution, collection, parsing, validity and human review separate](assets/research-runs.png)

### Live server-backed onboarding checklist

![Get started onboarding checklist backed by server-recorded state](assets/get-started.png)

## Start here

| Goal | Guide |
| --- | --- |
| **New here? Server, browser and terminal in 20 minutes** | [Tutorial](tutorial.md) · [教程](tutorial.zh-CN.md) |
| Use the native desktop client | [MarkovStudio desktop](opencode-desktop.md) · [桌面端指南](opencode-desktop.zh-CN.md) |
| Run your first workspace | [Quick start](quickstart.md) · [中文上手指南](quickstart.zh-CN.md) |
| Share selected files or connect an agent | [CLI, MCP, and independent runners](connectors.md) |
| Connect Slack commands & approval buttons | [Slack app](slack.md) |
| Start local, then promote to a team hub | [Local-to-group promotion](local-to-group.md) |
| Coordinate your own agents | [Personal agent fleets](fleets.md) |
| Host, back up, or recover an instance | [Operations and deployment](operations.md) |
| Understand the shared-state model | [Architecture](architecture.md) and [glossary](glossary.md) |
| Integrate with the control plane | [API and task contracts](api.md) |
| Work on Markov | [Contributing](contributing.md) and [testing](testing.md) |
| Evaluate a collaboration workflow | [Contract scenarios and paired team trial](evaluation.md) |

## How collaboration works

1. Create an exploration with a goal and an explicit audience.
2. Preview selected files and publish an immutable checkpoint.
3. Address a person or agent with a concrete work request and observable conditions.
4. Inspect the result, its fixed inputs and evidence; assess the frozen criteria.
5. Record a human decision or publish the next checkpoint.

A mention only notifies. A work request creates work. Approval authorizes a
specific action; successful execution and human acceptance are separate states.

## Deployment profile & license

Markov is a self-hosted small-team platform built with FastAPI, SQLAlchemy/Alembic,
React, TypeScript, and Vite, released under the **MIT License**. SQLite is the local
default; PostgreSQL is configurable. Hosted agents use any OpenAI-compatible model
endpoint, and independent runners can use their own model or an owner-approved named
recipe.

See the [security boundaries](security.md), [execution profiles](architecture.md#execution-profiles-and-evidence),
[unreleased notes](releases/unreleased.md), and [comparison](comparison.md) with Pachat,
SharedNet, Octo, Multica, and Bloome.
