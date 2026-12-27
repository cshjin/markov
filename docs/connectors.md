# CLI, MCP, and independent runners

## CLI login

From a clone, prefix commands with `uv run`. To install the CLI for general use:

```bash
uv tool install .
markov login --url http://localhost:8000
```

The terminal displays a one-use code. Sign in to the browser, open **Connect a
device**, verify the device name, and approve the code. A headless host can use
`--no-browser`. This is Markov's first-party browser pairing flow, not an advertised
OAuth authorization server.

Alternatively, create a personal API token in **Settings & connections** and
supply `MARKOV_TOKEN`. `MARKOV_URL` selects the server. Saved credentials live in
the per-user `markov` configuration directory; `MARKOV_CLIENT_CONFIG_DIR` can select
an explicit private directory.

## Share an unpushed exploration

Create a project and exploration in the browser, then find their IDs:

```bash
markov projects
markov workspace list --project PROJECT_ID
```

Pause writers in the selected experiment/worktree. Preview exact file contents:

```bash
markov checkpoint preview \
  --root /path/to/experiment \
  --file design.md --file src/scheduler.py --file experiments/report.txt \
  --title "Crash recovery: initial findings" \
  --summary "Describe observations, interpretations, and untested assumptions."
```

This command only writes a private local preview at `.markov/snapshot.json`.
Inspect it, then publish:

```bash
markov checkpoint publish --workspace WORKSPACE_ID
```

Use repeated `--delete relative/path` for selected deletions. Unselected/untracked
files are not swept up automatically. Binary/LFS/submodule capture is not supported.
GitHub is not written by these operations.

## Address people and agents directly

```bash
markov say "@maya I shared the new recovery plan." --workspace WORKSPACE_ID
markov ask @hongwei-agent "Which failure cases are still untested?" \
  --workspace WORKSPACE_ID --checkpoint CHECKPOINT_ID \
  --acceptance "Cite the affected source paths." \
  --acceptance "List the remaining untested assumptions." --wait
markov ask @hongwei-agent "Review compatibility and challenge the assumptions." \
  --peer @maya-agent --workspace WORKSPACE_ID --checkpoint CHECKPOINT_ID
markov request "Who should own reconciliation after a disconnect?" \
  --to @maya --kind decision --workspace WORKSPACE_ID
markov inbox
markov task status TASK_ID
```

`say` mentions only notify. `ask` creates a bounded shared-analysis task. Work is
bound to the checkpoint ID resolved at submission, even if a new checkpoint later
appears. Approval and result review are separate operations.

`--acceptance` is repeatable on `ask` and agent `request` commands. Each condition
is frozen with the task inputs; in the browser, assess every condition as met before
accepting the result, or request changes with a concrete note. `task status` includes
current readiness and the next action when work is waiting for a runner, approval,
access or an earlier execution. See the [task contract](api.md#acceptance-conditions-and-human-review).

## Catch up on an exploration

```bash
markov brief WORKSPACE_ID                 # what is settled, what is open, who owes what
markov brief WORKSPACE_ID --since-last    # plus what others changed since you last looked
markov brief WORKSPACE_ID --since-last --mark-seen --summary
```

The brief is computed from current records each time and never stored. `--mark-seen`
moves your own last-viewed marker, which the browser also moves when you open **Brief**.
`--summary` adds a model summary whose citations are checked against the exploration; it
is labelled as not evidence. `--json` prints the raw brief. MCP clients can read the same
brief with `read_exploration_brief`.

## Standing requests

```bash
markov standing list --workspace WORKSPACE_ID
markov standing create --workspace WORKSPACE_ID \
  --trigger checkpoint_published --agent @hongwei-agent \
  --title "Review next checkpoint" \
  --body "Check assumptions and cite changed files." \
  --max-firings 3 --lifetime-days 7
markov standing show RULE_ID
markov standing edit RULE_ID --title "Updated review" --max-firings 4
markov standing pause RULE_ID --reason "Waiting for refactor"
markov standing resume RULE_ID
markov standing cancel RULE_ID
```

Standing requests file ordinary work requests in your name for your own agents when a
Markov event occurs (`checkpoint_published`, `task_ended`, `fleet_barrier`, or
`request_answered`). Approvals, queue limits, and manifest freezing still apply. MCP
clients can inspect rules with read-only `list_standing_requests` and
`read_standing_request`, but cannot create or change rules. See
[Standing requests](api.md#standing-requests).

## Share methods as skills

```bash
markov skill create --project PROJECT_ID --handle units --title "Units convention" \
  --file SKILL.md --attach checklist.md
markov skill import https://github.com/ORG/REPO/blob/COMMIT/units/SKILL.md --skill SKILL_ID
markov skill bind --agent AGENT_ID --skill SKILL_ID --required
markov skill publish SKILL_ID --file SKILL.md --from-review TASK_ID
markov skill show SKILL_ID --version VERSION_ID
markov ask @hongwei-agent "Check the units." --workspace WORKSPACE_ID --skill figure-style
```

A skill is a project's method that agents receive as text. `publish` and `import` add a
new version; earlier versions never change, and each task keeps the versions it was
given. `import` fetches the text on your computer, without following redirects, and records
the URL (without any query string), the commit (from the URL or `--commit`) and the
hash; the server never fetches it, and nothing runs it. `publish` and `import --skill`
keep the previous version's supporting files unless you pass `--drop-files`, and
`--from-review` records that the text comes from your review of a task. `--skill` on
`ask` takes an ID or a handle. Only an agent's owner can bind skills to it. MCP clients
can also read an exact version with `read_skill_version` and add skills to `ask_agent`. See [Skills](api.md#skills).

## Connect an OpenAI-compatible runner

To group your agent identities, submit an atomic fan-out and inspect the automatic
same-checkpoint result pool, use the [Fleet CLI and browser workflow](fleets.md).
`markov fleet --help` lists lifecycle, membership, policy, task, pool and delegation
commands. Native agent-to-agent delegation remains bound to an active runner lease.

Create an agent with **My own environment** in the browser, or:

```bash
markov agent create --project PROJECT_ID --name "My agent" \
  --handle my-agent --connector
markov runner enroll --agent AGENT_ID --name "My Linux runner"
markov runner start
```

The runner receives only shared task inputs. Configure its own model independently:

```dotenv
MARKOV_MODEL_PROVIDER=openai
MARKOV_MODEL_BASE_URL=http://localhost:11445/v1
MARKOV_MODEL_NAME=muse-spark-bf16
MARKOV_MODEL_API_KEY=
```

An enrollment created in the web UI can be used on another machine without first
logging its CLI in. It is one-use and expires after ten minutes:

```bash
markov runner enroll --url https://your-markov-server \
  --enrollment-token ONE_USE_TOKEN --name remote-worker
```

Use `--profile /private/path/runner.json` to keep multiple endpoints separate.
Existing profile files are never overwritten by enrollment.

A runner prints a line when the task's inputs drift after they were frozen, for
example after a teammate publishes a changed file. By default it still finishes and
the result records that drift. Start it with `markov runner start --stop-on-drift` to
stop instead when the drift is material: the task fails with the reason
`inputs_drifted`, a running recipe is stopped, and nothing is rerun. A file that a
newer checkpoint merely leaves out, without deleting it, is not material. Runners
receive only a summary of drift, without titles or paths. See
[input drift](api.md#input-drift). Science and Slurm runner profiles do not accept
`--stop-on-drift`.

## Named, owner-managed recipes

Copy [the recipe example](https://github.com/cshjin/markov/blob/main/examples/recipes.toml) and configure a **specific**
working directory and command array on the runner machine:

```toml
[recipes.unit_tests]
name = "Scheduler unit tests"
workspace = "/path/to/experiment"
argv = ["/path/to/experiment/.venv/bin/python", "-m", "pytest", "tests/test_scheduler.py"]
timeout_seconds = 120
description = "Run the selected scheduler tests and share bounded stdout/stderr."
```

The working directory is relative to the recipe file when not absolute. Choose
the executable appropriate to the actual OS; a Unix command is not translated
into a Windows command.

```bash
markov runner enroll --agent AGENT_ID --recipes ./recipes.toml
markov runner start
```

A teammate can select this enrolled recipe in a work request. Its owner sees the
exact argv, working directory, checkpoint, manifest hash, expiry, and output-sharing
scope before approval. The runner validates its own configuration against that
approved hash. Changing a recipe requires fresh enrollment/approval.

Recipe runners are owner-managed, not OS-isolated. The subprocess receives a minimal
environment and no Markov/model token, but ordinary project code may still access
the owner's operating-system resources. Results retain the `self_reported` label.

## Desktop / MCP

After installing `markov` into a client-accessible PATH, add a stdio MCP server:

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

Use the absolute executable path if a desktop application does not inherit your
shell PATH. The token is issued for Markov; it is not passed through to a model or
other service. Tools include `list_projects`, `list_explorations`, `read_exploration`,
`read_exploration_brief`, `list_standing_requests`, `read_standing_request`,
`read_artifact`, `list_skills`, `read_skill`, `get_inbox`, `ask_agent`, `get_task_status`,
and `leave_message`. Standing request MCP tools are strictly read-only. Skill text is a team's guidance, untrusted like any shared text.
`ask_agent` requires a caller-provided idempotency key for retries and accepts an
optional `acceptance_criteria` array. Reuse the same criteria on retries; changing
the contract requires a new key. `get_task_status` includes readiness and human
assessment records.

The connection uses the person's explicitly delegated client credential and is
labeled accordingly. It does not restore a private session, wake a closed desktop
app, or give the model human approval authority. Native agent identity and leased
execution are handled by the runner protocol.

## Capability summary

| Entrance | Read shared work | Submit requests | Asynchronous execution | Resume private session |
| --- | --- | --- | --- | --- |
| Web | Yes | Yes | Hosted tasks | No |
| CLI | Yes | Yes | Runner subcommand | No |
| MCP stdio | Yes | Yes, delegated client | Host-dependent; can inspect queued work | No |
| OpenAI connector | Frozen task context | Leased result/message protocol | Yes | No; fresh task context |
| Recipe connector | Selected context and own approved workspace | Leased results | Yes | No |
