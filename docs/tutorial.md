# Tutorial: from zero to a shared result

This tutorial takes about 20 minutes. You will start a Markov server, open it in a
browser, connect the `markov` command on your own machine, run a small numerical study,
ask an agent about its figure, and share your own files. Every command below was run
as written against a fresh server.

Chinese version: [教程（中文）](tutorial.zh-CN.md).

## What runs where

Markov has one **server** per team. Everyone else connects to it.

```text
 YOUR MACHINES                      THE SERVER (one per team)
 browser            ── SSH ──>      web app + API
 markov CLI         ── SSH ──>      shared data (.markov/markov.db)
 runner (optional)  ── polls ─>     hosted agents ──> model endpoint
```

- The **server** stores shared work and runs *hosted agents*, which call an
  OpenAI-compatible model endpoint that you configure.
- The **browser** is where people read, discuss, decide and approve. When the server
  runs on another machine, the browser and the CLI reach it through an SSH tunnel; on
  your own laptop no tunnel is needed.
- The **`markov` command** (the CLI) works from any machine you sign in on. It publishes
  your files and results and can address agents.
- A **runner** is optional. It does an agent's work on hardware you control, with that
  machine's own model or approved commands.

| Word | What it means for you |
| --- | --- |
| Exploration | One research question: its goal, published versions, results, discussion and decisions. |
| Checkpoint | An immutable snapshot of selected files and findings that others and agents build on. |
| Research tab | An exploration's figures, runs, scientific inputs and compute connections. |
| Agent | A stable AI identity owned by a person. You ask it questions about fixed inputs. |
| Runner | A process on a machine you control that performs an agent's work there. |
| Inbox | The questions, reviews and approvals that need you or your agents. |

## Step 1 — Start the server

You need [uv](https://docs.astral.sh/uv/), Python 3.11+, Node 22.12+ or 24 LTS and
Git. Everything installs in user space; no `sudo`, Docker or GPU is required. The
repository is private, so ask the maintainer for access first.

```bash
gh repo clone cshjin/markov          # or: git clone git@github.com:cshjin/markov.git
cd markov
uv sync --all-extras
uv run markov up --demo
```

`up` creates `.env` from `.env.example`, prepares the database in `.markov/`, adds the
demo team, builds the web app the first time, and starts the server. When it is ready it
prints how to reach it:

```text
Markov 0.2.0a1 is serving 127.0.0.1:8000

  Open             http://localhost:8000
  Terminal client  markov login --url http://localhost:8000
  Hosted agents    muse-spark-bf16 at http://localhost:11445/v1
  Shared data      /home/you/markov/.markov/markov.db

Stop with Ctrl+C. Shared work stays in the database between restarts.
```

Keep this terminal open; the server runs until you press Ctrl+C. Later starts only need
`uv run markov serve`.

### On a remote machine or an HPC node

Run the same commands on that machine. The server only listens on `127.0.0.1`, so it is
not exposed to the network; you reach it through an SSH tunnel. When you start it over
SSH, the output contains the exact tunnel for that machine:

```text
  Open             http://localhost:8000
  From a laptop    ssh -J you@perlmutter.nersc.gov -N -L 8000:127.0.0.1:8000 you@nid001234
                   Run it on your laptop and keep it open, then open the URL above.
```

Copy that line into a terminal **on your laptop** and leave it running. With `-N`, the
terminal looks idle; that is expected. Then open `http://localhost:8000` in your laptop
browser.

!!! tip "On Perlmutter"
    - On a **login node**, the tunnel jumps through `perlmutter.nersc.gov` to the exact
      login node you are on, not a random one.
    - For longer sessions, start the server inside a job, for example
      `salloc --nodes 1 --qos interactive --time 02:00:00 --constraint cpu --account <project>`,
      then run `uv run markov serve` on the node. The printed tunnel names that compute
      node. The server stops when the job ends.
    - Nodes are shared. If port 8000 is taken, Markov stops before starting and suggests
      a free port: rerun with `--port 8017` and use the tunnel it prints.
    - `$SCRATCH` is purged. Keep a team server's checkout and `.markov/` on a
      persistent file system and use `markov backup`; see
      [operations](operations.md#perlmutter-remote-access).

When you pick another port with `--port`, the browser sign-in and device-login links
follow it automatically. Use the same number on both sides of the tunnel.

### Choose the model for hosted agents

Hosted agents call the model configured in `.env`:

```dotenv
MARKOV_MODEL_PROVIDER=openai
MARKOV_MODEL_BASE_URL=http://localhost:11445/v1
MARKOV_MODEL_NAME=muse-spark-bf16
MARKOV_MODEL_API_KEY=
```

The endpoint must be reachable **from the server machine**. Check it with:

```bash
uv run markov doctor
```

`Configured model is available.` means agent tasks can run. If the startup message says
the model is not reachable, agent tasks fail visibly until it is; Markov never replaces
a failed call with an invented answer. To look around without a model, set
`MARKOV_MODEL_PROVIDER=mock`; answers are then labeled deterministic test responses.
Restart the server after editing `.env`.

## Step 2 — Look around in the browser

Open `http://localhost:8000` and choose **Explore the demo workspace**. You are Hongwei,
a researcher in a demo project. To see the other side of a handoff, open a private
window and choose **Or join as Maya, your teammate**.

![Home: what needs you, explorations in progress, agent work and recent activity](assets/overview.png)

- **Home** shows what needs your judgment, the explorations in progress, agent work and
  recent activity.
- **Get started** (bottom left) is a live checklist of the next steps in this tutorial.
  Its commands already contain this server's address and your project ID, and each step
  turns *Done* only when the server has recorded it.
- **Explorations** lists the research questions. Open one: **Overview** summarizes the
  current checkpoint, **Research** holds figures and runs, **Discussion** is the shared
  conversation and **Decisions** records what people chose. The tabs after the divider
  keep the exact records: checkpoints, the work queue, evidence and history.

![Get started: a checklist that fills in this server's address and checks itself off](assets/get-started.png)

## Step 3 — Connect your terminal

Install the command once on the machine where you work, from a clone of the repository:

```bash
cd markov
uv tool install .
markov --version
```

If `markov` is not found, run `uv tool update-shell` and open a new terminal, or prefix
every command with `uv run` inside the clone instead of installing.

Sign in. Use the address you open in your browser:

```bash
markov login --url http://localhost:8000
```

The terminal shows a one-time code and opens the browser's **Connect a device** page.
Check the device name, enter the code and choose **Authorize this device**. The terminal
then prints `Connected as @you`. On a machine without a browser, add `--no-browser` and
open the printed link in your laptop browser. Your password never passes through the
terminal, and the credential can be revoked under **Settings & connections**.

```bash
markov projects
```

Copy the project `id`. (**Get started** shows the next commands with the ID filled in.)

## Step 4 — Run a small study from your machine

Create an empty folder and run the built-in example:

```bash
mkdir markov-example && cd markov-example
markov studio example --project PROJECT_ID --execute-local --yes
```

In a few seconds this publishes a small, fully specified study — explicit Euler for
y′ = −y at t = 1 with 10, 100 and 1,000 steps, compared with exp(−1) — runs the three
integrations **on your machine**, and shares their results and two figures. The output
ends with the exploration `url`, its `workspace_id` and the `figure_ids`. The example
checks the workflow; it is not a scientific result.

Open the `url`. The **Research** tab opens on the figures.

![The Research tab of an exploration: views with counts and a published figure](assets/exploration.png)

- **Figures & discussion**: hover or select points, filter your personal view (this never
  starts a computation), and download the SVG or the data with its definition.
- **Runs & budgets**: each run keeps execution, collection, parsing, validity and human
  review as separate states. A completed process is not a valid or accepted result.
  **Spec** and **Result** open the exact inputs and raw output.
- **Inputs & decisions**: the study as you would state it — problem, experiment contract,
  candidate methods, metrics and frozen specifications — plus research decisions and
  checkpoints.
- **Compute & facilities**: the working copies and runners allowed to compute here.

![Runs listed as a table with each state recorded separately](assets/research-runs.png)

## Step 5 — Ask about the evidence

In the browser, under **Figures & discussion**:

1. Select a point (for example, 100 steps) and write a **Scientific comment**.
2. Choose **Save annotation**. Annotations are discussion; they create no work.
3. Choose **Request agent analysis**, pick an agent such as `@hongwei-agent`, give the
   request a title and send it.

The agent receives the frozen figure, the selected results and your annotation, not a
screenshot or a summary. The answer arrives in the task panel and in your **Inbox**. Reviewing and
accepting it are separate, explicit steps.

The same question from the terminal:

```bash
markov studio ask WORKSPACE_ID @hongwei-agent \
  "Which step count reaches an absolute error below 1e-3?" --publication FIGURE_ID
markov task status TASK_ID --wait
```

`--publication` attaches the figure. Use the task `id` printed by the first command.
With a real model the answer takes about a minute.

## Step 6 — Share your own work

Markov shares only the files you name, without pushing anything to Git. From your own
project directory:

```bash
markov checkpoint preview --root . --file notes.md --file sweep.py \
  --title "Threshold sweep" --summary "Error for 100–1000 Euler steps; 1e-3 is near 185."
markov checkpoint publish --workspace WORKSPACE_ID
```

`preview` writes a private local preview to `.markov/snapshot.json` and shows the exact
files and hashes. `publish` names the exploration and its audience and asks twice before
uploading and publishing; answer `y`. Publishing again creates a new, separate
checkpoint, so publish once.

Ask an agent about the new state, and wait for the answer:

```bash
markov ask @hongwei-agent "What is still untested here?" --workspace WORKSPACE_ID --wait
```

To record what the team decided, use **Research decision** in the Research tab or the
**Decisions** tab. A decision keeps its rationale and the exact version it refers to.

## Step 7 — Bring your own compute (optional)

A runner does an agent's work on a machine you control. Create an agent that uses your
own environment, enroll this machine as its runner, and start it:

```bash
markov agent create --project PROJECT_ID --name "My workstation" --handle my-workstation --connector
markov runner enroll --agent AGENT_ID --name my-workstation
markov runner start
```

Use the `id` printed by the first command as `AGENT_ID`. Leave `runner start` running;
it picks up work addressed to `@my-workstation`, one task at a time, and calls the model
configured by that machine's own `MARKOV_MODEL_*` variables. Model keys never leave the
machine. `markov runner start --once` handles at most one task and exits.

To run commands — tests, simulations or analysis scripts — configure named recipes; their
owner approves the exact command before it runs. See
[CLI, MCP and runners](connectors.md#named-owner-managed-recipes). For numerical studies,
pairings and Slurm jobs, see [MarkovStudio research](studio.md#pairing-and-finite-execution).

## Invite your team

Under **People & agents**, choose **Invite a teammate** and send the link. Each person
opens the server through their own tunnel, signs in with their own account and runs
`markov login` on their own machines. Explorations are visible to project members, or to
the selected people you choose.

For real work, start a clean instance with `uv run markov up` (without `--demo`), set
`MARKOV_DEMO_ENABLED=false` in `.env`, and host it where it can keep running. Backups,
upgrades and PostgreSQL are covered in [operations](operations.md).

## Troubleshooting

| What you see | Why | What to do |
| --- | --- | --- |
| `Port 8000 is already in use on this machine…` | Another server, possibly another person's, uses the port. | Rerun with the suggested `--port`, then use the tunnel the server prints. |
| The browser cannot reach `localhost:8000`. | The tunnel is not running, or it points to another node. | Keep the printed `ssh … -N -L …` command running on your laptop; it names the exact node. |
| `ssh` says `Address already in use` on your laptop. | Something on your laptop uses that port. | Start the server with another `--port` and tunnel that number. |
| Sign-in fails: *This browser origin is not allowed.* | The browser port differs from the served port, or `MARKOV_APP_URL` points elsewhere. | Use the same port on both sides of the tunnel, or add the address to `MARKOV_ALLOWED_ORIGINS`. |
| The startup message says the model is not reachable. | The endpoint is down or not reachable from the server machine. | Run `uv run markov doctor`, fix `MARKOV_MODEL_*`, or use `MARKOV_MODEL_PROVIDER=mock` to try things out. |
| An agent task failed. | The real model call failed; Markov shows this instead of inventing an answer. | Open the task for the error, check `markov doctor`, then ask again. |
| `markov: command not found` | uv's tool directory is not on your `PATH`. | Run `uv tool update-shell`, or use `uv run markov` inside the clone. |
| The CLI says *Cannot reach Markov at … Check the server or SSH tunnel.* | The server is stopped or the tunnel is closed. | Start the server and keep the tunnel open. |
| The CLI says *Your session has expired or was revoked. Sign in again.* | The 30-day device credential ended, or it was revoked. | Run `markov login --url …` again. |
| A runner prints `No eligible work is queued.` | No task is addressed to that runner's agent. | Ask that agent (`@handle`) in the browser or with `markov ask`. |
| The server stopped on Perlmutter. | The job ended or the login session closed. | Start it again; data in `.markov/` remains unless scratch was purged. |

## Command cheat sheet

| Task | Command |
| --- | --- |
| Start or restart the server | `uv run markov up --demo` · `uv run markov serve [--port N]` |
| Check the model | `uv run markov doctor` |
| Install and sign in | `uv tool install .` · `markov login --url http://localhost:8000` |
| Find IDs | `markov projects` · `markov workspace list --project ID` |
| Run the example study | `markov studio example --project ID --execute-local --yes` |
| Ask about a figure | `markov studio ask WS @agent "…" --publication FIGURE_ID` |
| Ask about the current checkpoint | `markov ask @agent "…" --workspace WS --wait` |
| Follow a task | `markov task status TASK_ID --wait` |
| Share files | `markov checkpoint preview …` · `markov checkpoint publish --workspace WS` |
| Read your inbox | `markov inbox` |
| Run a runner | `markov runner enroll --agent ID` · `markov runner start` |
| Back up a SQLite server | `uv run markov backup` |

## Next

- [MarkovStudio research](studio.md): definitions, campaigns, figures and research
  checkpoints for your own studies.
- [CLI, MCP and runners](connectors.md): desktop tools, recipes and remote runners.
- [MarkovStudio desktop](opencode-desktop.md): the same interface beside your private
  agent sessions.
- [Architecture](architecture.md) and [glossary](glossary.md): the exact meaning of each
  state.
