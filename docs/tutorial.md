# Tutorial: from zero to a shared result

This tutorial takes about 20 minutes. You will start a Markov server, open it in a
browser, connect the `markov` command on your own machine, run a small numerical study,
ask an agent about its figure, and share your own files. Every command was tested
against a fresh server. Words in capitals, such as `PROJECT_ID`, are values you copy
from an earlier step.

Chinese version: [教程（中文）](tutorial.zh-CN.md).

## What runs where

Markov has one **server** per team. Everyone else connects to it.

```text
 your machines                     the server (one per team)
 browser ──────┐
 markov CLI ───┼── SSH tunnel ──>  web app + API
 runner ───────┘   (if remote)     ├─ shared data: .markov/markov.db
                                   └─ hosted agents ──> model endpoint
```

- The **server** stores shared work and runs *hosted agents*, which call an
  OpenAI-compatible model endpoint that you configure.
- The **browser** is where people read, discuss, decide and approve.
- The **`markov` command** (the CLI) works from any machine you sign in on. It publishes
  your files and results and can address agents.
- A **runner** is optional. It does an agent's work on hardware you control, with that
  machine's own model or approved commands.

When the server runs on another machine, all three reach it through an SSH tunnel; with
everything on your own laptop no tunnel is needed.

| Word | What it means for you |
| --- | --- |
| Exploration | One research question: its goal, published versions, results, discussion, brief and decisions. |
| Checkpoint | An immutable snapshot of selected files and findings that others and agents build on. |
| Research tab | An exploration's figures, runs, scientific inputs and compute connections. |
| Agent | A stable AI identity owned by a person. You ask it questions about fixed inputs. |
| Runner | A process on a machine you control that performs an agent's work there (model, recipe, numerical plugin, Slurm, or ACP coding agent). |
| Inbox | Grouped open items that need your approval, a human decision, a result review, or FYI. |

## Step 1 — Start the server

You need [uv](https://docs.astral.sh/uv/), Python 3.11+, Node 22.12+ or 24 LTS and
Git. Everything installs in user space; no `sudo`, Docker or GPU is required. The
repository is private, so ask the maintainer for access first.

On your own computer:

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
Markov 0.2.0a5 is serving 127.0.0.1:8000

  Open             http://localhost:8000
  Terminal client  markov login --url http://localhost:8000
  Hosted agents    muse-spark-bf16 at http://localhost:11445/v1
  Shared data      /home/you/markov/.markov/markov.db

Stop with Ctrl+C. Shared work stays in the database between restarts.
```

Keep this terminal open; the server runs until you press Ctrl+C. Later starts only need
`uv run markov serve`.

### On a remote machine or an HPC node

The server listens only on the machine's loopback address, `127.0.0.1`. Other computers
cannot reach it, but **other people logged in to the same machine can**. You reach it
from your laptop through an SSH tunnel, and the server prints the exact command for that
machine:

```text
  Open             http://localhost:8000
  From a laptop    ssh -J you@perlmutter.nersc.gov -N -L 8000:127.0.0.1:8000 you@nid001234
                   Run it on your laptop, keep it open, then open http://localhost:8000.
```

Copy that line into a terminal **on your laptop** and leave it running. With `-N`, the
terminal looks idle; that is expected. Then open `http://localhost:8000` in your laptop
browser.

!!! warning "Shared machines: the demo and open registration"
    Other people logged in to the same machine — a Perlmutter login node, or a compute node
    shared with other jobs — can open your server:

    - The demo sign-in has no password, so anyone there could act as the demo user. Try the
      demo on your own computer or on a node allocated to you alone. On a shared machine,
      start with `uv run markov up` (without `--demo`), choose **Create an account** in the
      browser and use a password. If you started with the demo before, turn it off with
      `uv run markov up --no-demo`.
    - Anyone there can also create an account and use your configured model through their
      own agents. Once your colleagues have signed up, set
      `MARKOV_ALLOW_REGISTRATION=false` in `.env` and restart; existing accounts can still
      accept invitations.

    The server prints these warnings whenever they apply.

!!! tip "On Perlmutter"
    - **Tools.** Install uv in your home directory with
      `curl -LsSf https://astral.sh/uv/install.sh | sh`, then `source $HOME/.local/bin/env`
      (or open a new shell). Node is not installed by default; for example
      `module load python` and then
      `conda create -y -p /global/cfs/cdirs/<project>/<you>/node22 -c conda-forge --override-channels nodejs=22`
      and `conda activate` that path. `gh` is optional; `git clone` works.
    - **Where.** Keep the checkout and `.markov/` on CFS, for example
      `/global/cfs/cdirs/<project>/<you>/markov`. `$HOME` is small (40 GB) and `$SCRATCH`
      is purged after eight weeks. Back up with `uv run markov backup`.
    - **Which node.** A login node is shared. For a node of your own, start an interactive
      job, for example
      `salloc --nodes 1 --qos interactive --time 02:00:00 --constraint cpu --account <project>`,
      and start the server there: `uv run markov up` the first time (it prepares `.env`, the
      database and the web app; add `--demo` only on such a node of your own), then
      `uv run markov serve`. It is charged as a whole node and the server stops when the job
      ends. A `shared` QOS job shares the node and its loopback address with other people. A
      team server that must stay up belongs on a service host, such as a lab VM or NERSC Spin.
    - **SSH from your laptop.** Run NERSC's `sshproxy` script once a day; it writes
      `~/.ssh/nersc`, valid for 24 hours. Then add to `~/.ssh/config` on your laptop:

        ```text
        Host perlmutter.nersc.gov nid?????? login??
            User <your NERSC user name>
            IdentityFile ~/.ssh/nersc
            IdentitiesOnly yes
        ```

        The short names `nid??????` (compute nodes) and `login??` (login nodes) are reached
        only through `perlmutter.nersc.gov`. The printed `ssh -J …` tunnel then authenticates
        both hops with that key, without asking for MFA twice. An SSH session can only reach a
        compute node while you have a job on it.
    - **Ports.** Nodes are shared, so port 8000 may be taken. Markov stops before starting
      and suggests a free port: rerun with, for example, `--port 8017` and use the tunnel
      it prints.

When you pick another port with `--port` (or `MARKOV_PORT` in `.env`), the browser sign-in
and device-login links follow it automatically. Use the same number on both sides of the
tunnel.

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

`Configured model is available.` means agent tasks can run. If you configure optional
per-agent hosted model profiles in `MARKOV_MODEL_PROFILES`, `markov doctor` probes each
named profile after checking the default endpoint (if the default endpoint is unreachable,
`markov doctor` exits with an error before probing profiles). If the startup message says
the model is not reachable, or that the endpoint does not list this model, agent tasks
fail visibly until it is fixed; Markov never replaces a failed call with an invented
answer. To look around without a real model, set `MARKOV_MODEL_PROVIDER=mock` for the
instance default (and unset any real `MARKOV_MODEL_PROFILES` or configure them with
`"provider": "mock"` for a fully deterministic trial); answers are then labeled
deterministic test responses. Restart the server after editing `.env`.

## Step 2 — Look around in the browser

Open `http://localhost:8000`.

- With the demo, choose **Explore the demo workspace**. You are Hongwei, a researcher in a
  demo project, and your agent is `@hongwei-agent`. To see the other side of a handoff,
  open a private window and choose **Or join as Maya, your teammate**.
- Without the demo, choose **Create an account**, then **Create your first project**. Then
  create the agent you will ask questions: under **People & agents**, choose
  **Add your agent** and **Create agent identity**. Its handle is `<your handle>-agent`.

![Home: what needs you, explorations in progress, agent work and recent activity](assets/overview.png)

- **Home** shows what needs your judgment, the explorations in progress, agent work and
  recent activity.
- **Inbox** groups open items into what needs your approval, a human decision, a result
  review, or FYI.
- **Get started** (bottom left) is a live checklist of the next steps in this tutorial.
  Its commands already contain this server's address and your project ID, a step is marked
  done only when the server has recorded that you did it, and hiding or restoring the
  setup card on **Home** persists on your account.
- **Explorations** lists the research questions. Open one: the **Team & agents** strip
  near the top groups everyone in the exploration's audience (starting with **You**) alongside
  their agents; hover, focus, or click any agent chip to inspect its mode, model, acceptance
  policy, skills, and readiness, or launch **Ask `@handle`** directly. Below it, **Overview**
  summarizes the current checkpoint, **Brief** computes a live catch-up (what is settled, what is
  open, material input drift, open objections and changes since you last looked), **Research**
  holds figures and runs, **Discussion** is the shared conversation (typing an `@agent` mention in
  **Message** mode keeps it discussion-only while offering a one-click switch or **Ask `@handle`
  to take this** on posted messages to open a prefilled request; both Discussion messages and
  Markdown artifact previews render Mermaid diagrams with Diagram/Source, Expand, Copy, and SVG
  export controls, bundled LaTeX/KaTeX math including `$...$`, `$$...$$`, `\(...\)`, and `\[...\]`,
  and copyable fenced code blocks with zero external CDN requests), and **Decisions** records what
  people chose. **Standing requests** in the header manages bounded rules
  that file ordinary requests for your own agents when named events occur. The tabs after
  the divider keep the exact records: **Checkpoints**, **Work queue**, **Evidence** and
  **History**.
- Under **Team & agents** in the sidebar, **People & agents** manages teammates, agent
  cards, delegation policies and each agent's **Audit** timeline; **Skills** holds
  reusable project methods frozen into tasks as text; and **Outcomes** summarizes
  completed work, reviews, failure classes and reported usage.

![Get started: a checklist that fills in this server's address and checks itself off](assets/get-started.png)

## Step 3 — Connect your terminal

Use the `markov` command on a machine that can reach the server.

**On your laptop** (recommended). Install uv and Git, clone the repository, and install
the command once:

```bash
gh repo clone cshjin/markov && cd markov
uv tool install .
markov --version
markov login --url http://localhost:8000
```

If the server is remote, keep its tunnel running. `login` shows a one-time code and
opens the browser's **Connect a device** page. Enter the code, choose **Find device**,
check the device name and choose **Authorize this device**. The terminal then prints
`Connected as @you`. If `markov` is not found, run `uv tool update-shell` and open a new
terminal.

**In a shell on the server machine itself**, install the command the same way from the
clone you started the server from (`uv tool install .`), and sign in with `--no-browser`:

```bash
markov login --url http://localhost:8000 --no-browser
```

Open the printed link in your laptop browser. A different cluster node cannot reach the
server's loopback address; use the node the server runs on.

Your password never passes through the terminal, and the credential can be revoked
under **Settings & connections**.

```bash
markov projects
```

Copy the project `id`. (**Get started** shows the next commands with the ID filled in.)

## Step 4 — Run a small study from your machine

Start from the Markov clone and step out of it, because the example records the Git
repository of the folder it runs in. Create a folder next to the clone and run the
built-in example:

```bash
cd ..
mkdir -p markov-example && cd markov-example
markov studio example --project PROJECT_ID --execute-local --yes
```

In a few seconds this publishes a small, fully specified study — explicit Euler for
y′ = −y at t = 1 with 10, 100 and 1,000 steps, compared with exp(−1) — runs the three
integrations **on your machine**, and shares their results and two figures. The output
ends with the exploration `url`, its `workspace_id` and the `figure_ids`. The example
checks the workflow; it is not a scientific result.

Open the `url`. The **Research** tab opens on the figures.

![The Research tab of an exploration: views with counts and a published figure](assets/exploration.png)

- **Figures & discussion**: hover over or select points, use **Filter my view** for a
  personal filter (it never starts a computation), and download the SVG or the data with
  its definition.
- **Runs & budgets**: each run shows its method and parsed results, and keeps execution,
  collection, parsing, validity and human review as separate states. A completed process
  is not a valid or accepted result. **Spec** and **Result** open the exact inputs and raw
  output.
- **Inputs & decisions**: the study as you would state it — problem, experiment contract,
  candidate methods, metrics and frozen specifications — plus research decisions and
  checkpoints.
- **Compute & facilities**: the working copies and runners allowed to compute here.

![Runs listed as a table with method, results and each state recorded separately](assets/research-runs.png)

## Step 5 — Ask about the evidence

In the browser, under **Figures & discussion**:

1. Select a point (for example, 100 steps) and write a **Scientific comment**.
2. Choose **Save annotation**. Annotations are discussion; they create no work.
3. On the saved comment, choose **Request agent analysis**, pick your agent
   (`@hongwei-agent` in the demo), give the request a title and send it. Only agents that
   can answer questions are listed; an agent whose runner only computes, such as the
   example's `@numerical-…`, is not.

The agent receives the frozen figure, the selected results and your annotation, not a
screenshot or a summary. The answer arrives in the task panel and in your **Inbox**.
Reviewing and accepting it are separate, explicit steps.

The same question from the terminal, waiting for the answer. `AGENT` is your agent's
handle: `hongwei-agent` in the demo, otherwise the one you created in Step 2.

```bash
markov studio ask WORKSPACE_ID @AGENT \
  "Which step count reaches an absolute error below 1e-3?" --publication FIGURE_ID --wait
```

`--publication` attaches the figure. The command prints `Handed off → task …` and then
the answer; with a real model that takes about a minute. Without `--wait` it returns at
once, and `markov task status TASK_ID --wait` follows the task later.

If someone later publishes a newer version of a frozen file, decision, or research
publication, or adds a new annotation on a frozen figure, Markov reports **input drift**
in the task drawer and CLI output. Drift informs review; it never alters frozen inputs or
reruns the task automatically.

## Step 6 — Share your own work

Markov shares only the files you name, without pushing anything to Git. Use your own
project directory, or create two small files next to the example folder to follow along:

```bash
cd .. && mkdir -p threshold-study && cd threshold-study
printf '# Threshold sweep\nThe 1e-3 absolute error is reached near 185 Euler steps.\n' > notes.md
printf 'import math\nfor n in (100, 185, 200, 1000):\n    print(n, abs((1 - 1 / n) ** n - math.exp(-1)))\n' > sweep.py
markov checkpoint preview --root . --file notes.md --file sweep.py \
  --title "Threshold sweep" --summary "Error for 100 to 1000 Euler steps; 1e-3 is near 185."
markov checkpoint publish --workspace WORKSPACE_ID
```

`preview` writes a private local preview to `.markov/snapshot.json` and shows the exact
files and hashes. `publish` names the exploration and its audience and asks twice before
uploading and publishing; answer `y`. Publishing again creates a new, separate
checkpoint, so publish once.

Ask an agent about the new state, and wait for the answer:

```bash
markov ask @AGENT "What is still untested here?" --workspace WORKSPACE_ID --wait
```

When a question needs pushback or shared methods, `markov ask` also supports multi-seat
patterns and reusable project skills — all frozen into the task manifest:

- **Peer review & objection ledger**: add `--peer @CHALLENGER` (for example `@maya-agent`
  in the demo) and optionally `--gap-finder @GAP_FINDER`. Critique seats raise structured
  objections against claims, inputs, or acceptance criteria, and the synthesis must answer
  every objection (`addressed`, `rejected`, or `open`) before the result publishes.
- **Roundtable**: repeat `--roundtable @PEER` (up to three hosted agents) for independent,
  blind answers synthesized while preserving disagreement.
- **Project skills**: repeat `--skill SKILL_HANDLE` to freeze an immutable `SKILL.md`
  method version as text guidance for that request (never executed).

Catch up on what is settled, open, drifted, or disputed at any time — in the browser's
**Brief** tab or from your terminal:

```bash
markov brief WORKSPACE_ID --since-last --mark-seen
```

To file an ordinary request automatically for your own agents whenever a new checkpoint is
published or a named task ends, open **Standing requests** in the exploration header or
use `markov standing create`. To record what the team decided, use **Research decision**
in the Research tab or the **Decisions** tab. A decision keeps its rationale and the exact
version it refers to.

## Step 7 — Bring your own compute (optional)

A runner does an agent's work on a machine you control. Create an agent that uses your
own environment, enroll this machine as its runner, and start it. Handles are unique
within a project, so put your name in it:

```bash
markov agent create --project PROJECT_ID --name "Ada workstation" --handle ada-workstation --connector
markov runner enroll --agent AGENT_ID
markov runner start
```

Use the `id` printed by the first command as `AGENT_ID`. `runner start` prints
`Runner … is waiting for work …` and then one line for each task it claims; leave it
running. It handles work addressed to `@ada-workstation`, one task at a time, and calls
the model configured by that machine's own `MARKOV_MODEL_*` variables. Model keys never
leave the machine. `markov runner start --once` handles at most one task and exits, and
`--stop-on-drift` stops a running outbound task as `inputs_drifted` if its frozen inputs
change materially (nothing is rerun).

To run local commands — tests, simulations or analysis scripts — configure named recipes;
their owner approves the exact command before it runs. See
[CLI, MCP and runners](connectors.md#named-owner-managed-recipes). To drive a local coding
agent over the Agent Client Protocol (`--acp` and `markov runner enroll-acp`), see
[Coding agents through ACP](connectors.md#coding-agents-through-acp). For numerical
studies, pairings and Slurm jobs, see
[MarkovStudio research](studio.md#pairing-and-finite-execution).

## Invite your team

Under **People & agents**, the project owner chooses **Invite a teammate** and sends the
link. Each person opens the server through their own tunnel, signs in with their own
account and runs `markov login` on their own machines. Explorations are visible to
project members, or to the selected people you choose.

For real work, start a clean instance with `uv run markov up` (without `--demo`), keep
`MARKOV_DEMO_ENABLED=false` in `.env`, and host it where it can keep running. Backups,
upgrades and PostgreSQL are covered in [operations](operations.md).

## Troubleshooting

| What you see | Why | What to do |
| --- | --- | --- |
| `Port 8000 is already in use on this machine…` | Another server, possibly another person's, uses the port. | Rerun with the suggested `--port`, then use the tunnel the server prints. |
| The browser cannot reach `localhost:8000`. | The tunnel is not running, or it points to another node. | Keep the printed `ssh … -N -L …` command running on your laptop; it names the exact node. |
| `ssh` asks for your password and one-time code twice. | Both hops of `-J` authenticate separately. | Run `sshproxy` and use the `~/.ssh/config` entry from Step 1. |
| `ssh` says `Address already in use` on your laptop. | Something on your laptop uses that port. | Start the server with another `--port` and tunnel that number. |
| Sign-in fails: *This browser origin is not allowed.* | The browser port differs from the served port, or `MARKOV_APP_URL` points elsewhere. | Use the same port on both sides of the tunnel, or add the address to `MARKOV_ALLOWED_ORIGINS`. |
| The startup message says sign-in links use `MARKOV_APP_URL=…`, *not this port*. | `.env` names another address for this server. | Unless a proxy serves that address, set `MARKOV_APP_URL` in `.env` to the address the server prints. |
| The startup message says the model is not reachable. | The endpoint is down or not reachable from the server machine. | Run `uv run markov doctor`, fix `MARKOV_MODEL_*`, or use `MARKOV_MODEL_PROVIDER=mock` to try things out. |
| **Request agent analysis** lists no agent, or the CLI says *This agent is not a participant in the exploration.* | No agent here can answer questions, or the handle is mistyped. | Add your agent under **People & agents** (Step 2) and use its handle. |
| An agent task failed. | The real model call failed; Markov shows this instead of inventing an answer. | Open the task for the error, check `markov doctor`, then ask again. |
| `markov: command not found` | uv's tool directory is not on your `PATH`. | Run `uv tool update-shell`, or use `uv run markov` inside the clone. |
| The CLI says *Cannot reach Markov at … Check the server or SSH tunnel.* | The server is stopped, the tunnel is closed, or the CLI runs on another node. | Start the server and keep the tunnel open; on a cluster, use the server's node. |
| The CLI says *Your session has expired or was revoked. Sign in again.* | The 30-day device credential ended, or it was revoked. | Run `markov login --url …` again. |
| `markov runner start --once` prints `No eligible work is queued.` | No task is addressed to that runner's agent. | Ask that agent (`@handle`) in the browser or with `markov ask`. |
| The server stopped on Perlmutter. | The job ended or the login session closed. | Start it again; data in `.markov/` remains unless it was on purged scratch. |

## Command cheat sheet

| Task | Command |
| --- | --- |
| Start or restart the server | `uv run markov up --demo` · `uv run markov serve [--port N]` |
| Turn the demo entrance off | `uv run markov up --no-demo` |
| Check the model & profiles | `uv run markov doctor` |
| Install and sign in | `uv tool install .` · `markov login --url http://localhost:8000` |
| Find IDs | `markov projects` · `markov workspace list --project ID` |
| Run the example study | `markov studio example --project ID --execute-local --yes` |
| Ask about a figure | `markov studio ask WS @agent "…" --publication FIGURE_ID --wait` |
| Ask about the current checkpoint | `markov ask @agent "…" --workspace WS [--peer @rev] [--skill NAME] --wait` |
| Catch up on an exploration | `markov brief WS [--since-last --mark-seen]` |
| Follow a task | `markov task status TASK_ID --wait` |
| Share files | `markov checkpoint preview …` · `markov checkpoint publish --workspace WS` |
| List skills or standing rules | `markov skill list --project ID` · `markov standing list --workspace WS` |
| Read your inbox or digest | `markov inbox` · `markov inbox --digest` |
| Run a connector or ACP runner | `markov runner enroll --agent ID` · `markov runner enroll-acp --agent ID --profiles ./acp.toml` · `markov runner start [--stop-on-drift]` |
| Back up a SQLite server | `uv run markov backup` |

## Next

- [MarkovStudio research](studio.md): definitions, campaigns, figures and research
  checkpoints for your own studies.
- [CLI, MCP and runners](connectors.md): desktop tools, skills, standing requests,
  recipes, ACP coding agents and remote runners.
- [Start local, share with your group](local-to-group.md): promote local explorations to a
  team hub with explicit provenance (`markov share`).
- [MarkovStudio desktop](opencode-desktop.md): the same interface beside your private
  agent sessions on the pinned OpenCode V2 Rust/Rune engine.
- [Architecture](architecture.md) and [glossary](glossary.md): the exact meaning of each
  state.
