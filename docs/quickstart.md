# Quick start

Run a local Markov workspace, try a handoff, and connect your own tools.
For the Chinese walkthrough, see [中文上手指南](quickstart.zh-CN.md).

!!! tip "First time?"
    The [20-minute tutorial](tutorial.md) ([中文](tutorial.zh-CN.md)) explains what runs
    where and walks through a remote server, your terminal, a small numerical study and an
    optional runner, with troubleshooting.

## Requirements

- Python 3.11+ and [uv](https://docs.astral.sh/uv/).
- Node 22.12+ or 24 LTS.
- Git and access to the repository.

The local profile installs in user space and uses SQLite. The commands below use
the GitHub CLI to clone the repository; an existing checkout also works.

## Install and start

```bash
gh repo clone cshjin/markov
cd markov
uv sync --all-extras
uv run markov up --demo
```

The server prints the address to open, the SSH tunnel to use when it runs on a remote
host, and the `markov login` command. Open **http://localhost:8000** and choose
**Explore the demo workspace**. Open another browser session and choose
**Or join as Maya** to try the other side of a handoff. **Get started** in the app is a
live checklist of the next steps.

`up` creates `.env` if needed, migrates the database, seeds the demo, builds the
frontend when needed, and starts the app. For later starts:

```bash
uv run markov serve
```

For a clean team workspace, use `uv run markov up` without `--demo` and create an
account. Turn the demo entrance off with `uv run markov up --no-demo` (it sets
`MARKOV_DEMO_ENABLED=false`) when using real accounts.

## Configure a model

The supplied local profile expects an OpenAI-compatible service at:

```dotenv
MARKOV_MODEL_PROVIDER=openai
MARKOV_MODEL_BASE_URL=http://localhost:11445/v1
MARKOV_MODEL_NAME=muse-spark-bf16
MARKOV_MODEL_API_KEY=
```

Set these values in `.env` for your service. The listener must be reachable from
the API host; Markov does not start a model server. Check the configured endpoint:

```bash
uv run markov doctor
```

Use `MARKOV_MODEL_PROVIDER=mock` for deterministic, visibly labeled fixtures.
A failed real model call becomes a failed task rather than a mock result.
Full settings, budgets, and pricing options are documented in
[`.env.example`](https://github.com/cshjin/markov/blob/main/.env.example).

## Try a handoff

1. Open **Rethinking the task scheduler** in the demo project.
2. Inspect **c2**, its selected source files, and the earlier checkpoint.
3. Open **Discussion** and mention a person to send a notification.
4. Choose **Ask an agent**, provide a goal, and optionally pick a collaboration pattern:
   a solo answer, a peer review (draft → review → synthesis), or a roundtable with
   up to three agents answering independently before one synthesis. Agent cards show
   each agent's tagline and capabilities to help you choose.
5. Use **Inbox** to answer a human request or approve an exact action.
6. Review the result and choose **Use in a new checkpoint** to publish the next
   shared state.
7. Open **Brief** to see what is settled, what is open and who owes what. Next time it
   starts with what others changed since you last looked. **Summarize with the model**
   adds a cited summary, labelled as not evidence.

Inspect evidence and review status separately: a model's analysis does not mean
an experiment ran, and a completed task does not mean a person accepted it.

## Connect your tools

```bash
uv run markov login --url http://localhost:8000
uv run markov projects
uv run markov inbox
```

Continue with [CLI, MCP, and independent runners](connectors.md) to publish selected
uncommitted files, address an agent, or enroll a runner. For SSH access and durable
hosting, use [Operations and deployment](operations.md).
