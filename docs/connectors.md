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
`markov checkpoint preview` automatically captures a sanitized local Git remote URL
(credentials stripped), current `git_branch`, `base_commit`, and `git_dirty` flag into
the snapshot metadata, disclosing when uncommitted local changes exist. GitHub is never
written by these operations.

## Bind a Git or GitHub repository to an exploration

Bind an explicit Git, GitHub, or GitLab repository reference (or inspect a local checkout
with `--from-local .`) so checkpoints, artifact viewers, anchored comments, and task panels
display deterministic `path@commit#L10-L18` references and clickable GitHub/GitLab deep links:

```bash
markov workspace bind-git WORKSPACE_ID \
  --repo https://github.com/ORG/REPO \
  --branch main \
  --commit a1b2c3d4e5f6 \
  --subdir packages/scheduler

markov workspace bind-git WORKSPACE_ID --from-local .
markov workspace bind-git WORKSPACE_ID --clear
```

Embedded credentials (`https://user:token@...`), query strings, fragments, and unsafe schemes
are refused (`422 INVALID_GIT_URL`); `--from-local` strips any credentials from `origin`
before sending the sanitized remote URL. Binding requires exploration-owner or project-owner
authority and refuses archived explorations, runner credentials, and MCP clients. See
[Exploration Git and GitHub bindings](api.md#exploration-git-and-github-bindings).

## Promote a local exploration to a team hub

When work started in a local Markov SQLite database is ready to share with a group,
preview and promote selected checkpoints, decisions, and evidence with `markov share`:

```bash
markov share preview --local-db .markov/markov.db --workspace LOCAL_WS_ID \
  --checkpoint c1 --include-decisions --include-evidence --project HUB_PROJECT_ID
markov share promote --local-db .markov/markov.db --workspace LOCAL_WS_ID \
  --checkpoint c1 --include-decisions --include-evidence --project HUB_PROJECT_ID
markov share status --local-db .markov/markov.db --workspace LOCAL_WS_ID \
  --project HUB_PROJECT_ID
```

The CLI opens the local SQLite database read-only, never reads credentials, runner tokens,
passwords, or private sessions, maps local agents only to your own hub agents
(`--map-agent local=hub`), and persists a private resume key so retries after a network
interruption resume with zero duplicates. See
[Start local, share with your group](local-to-group.md).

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
markov inbox --digest
markov agent audit @hongwei-agent --project PROJECT_ID --limit 50
markov agent suspend @hongwei-agent --reason "Rotating runner host" --project PROJECT_ID
markov project outcomes --project PROJECT_ID --days 30
markov project emergency-stop --reason "Incident response halt" --project PROJECT_ID
markov task status TASK_ID
```

`say` mentions only notify. `ask` creates a bounded shared-analysis task. Work is
bound to the checkpoint ID resolved at submission, even if a new checkpoint later
appears. Approval and result review are separate operations. `inbox --digest` groups
open items into `needs_approval`, `needs_decision`, `awaiting_review`, and `fyi`.
`agent audit` shows an agent identity's authorized lifecycle and visible-exploration
timeline (`--json` for machine output), `agent suspend` atomically pauses an agent,
revokes its external runners (pass `--keep-runners` to retain credentials), cancels
queued/approval-waiting work, requests stops on running tasks, and pauses standing
requests naming that agent, and `project emergency-stop` triggers the audited
project-wide kill switch (also pausing active working-copy pairings; project or team
owner only; pass `--keep-runners` or `--json` as needed). MCP clients cannot suspend
agents or trigger the emergency kill switch (`403`). `project outcomes` summarizes accepted
results, review turnaround, canonical failure classes, and honest reported usage
(prefixed with `≥` whenever any completed or failed task lacks token or cost data).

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

## Anchored artifact comments

```bash
markov comment list ARTIFACT_ID --status open --limit 50 --offset 0
markov comment add ARTIFACT_ID --body "Verify lease fencing on retry." --lines 10-15
markov comment promote COMMENT_ID --to @hongwei-agent \
  --title "Audit lease fencing" --body "Check stale epoch rejection."
markov comment resolve COMMENT_ID
```

Comments attach to one immutable artifact version and never start agent work implicitly.
`promote` explicitly turns a comment into a normal work request (for an agent or a person),
anchored to the comment's checkpoint with `source_comment` frozen into the task manifest.
MCP clients can read comments with the strictly read-only `list_artifact_comments` tool,
and cannot create, resolve, or promote comments. See
[Anchored artifact comments](api.md#anchored-artifact-comments).

## Section-level proposed edits

```bash
markov ask @hongwei-agent "Clarify lease reconciliation invariants." \
  --workspace WORKSPACE_ID --checkpoint CHECKPOINT_ID \
  --section ARTIFACT_ID:10-18 --section-heading "Reconciliation" --wait
markov task preview-edit TASK_ID
markov checkpoint publish --draft DRAFT_ID --sha256 MANIFEST_SHA256
```

`--section ARTIFACT_ID:START-END` (available on `markov ask` and `markov request --kind analysis`)
freezes that exact checkpoint artifact and line range into the task manifest so hosted
models, OpenAI connectors, and `acp_read` ACP coding agents can optionally return a
validated, secret-redacted `proposed_edit` suggestion (native OpenCode stateless generation
focuses on prose analysis and does not currently emit `proposed_edit`).
`markov task preview-edit` creates an author-only checkpoint draft checked against the
exploration's current checkpoint (refusing `409 STALE_BASE_ARTIFACT` if the file changed
since freezing), prints a bounded unified diff alongside the exploration's audience, and
prints the draft ID and exact manifest hash for explicit publication via
`markov checkpoint publish --draft DRAFT_ID --sha256 MANIFEST_SHA256` (`--draft` cannot be
combined with `--workspace`, and `--yes` requires an explicit `--sha256`). See
[Section-level proposed edits](api.md#section-level-proposed-edits).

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

## Coding agents through ACP

An ACP runner drives local coding agents that speak the
[Agent Client Protocol](https://agentclientprotocol.com) (JSON-RPC over stdio), such as
`opencode acp`, `gemini --acp`, `codex-acp` and `claude-agent-acp`. See
[ADR 0010](adr/0010-acp-coding-agents.md).

This leaves MarkovStudio's OpenCode V2 stateless-generation contract
([#45](https://github.com/cshjin/markov/issues/45), [ADR 0006](adr/0006-opencode-native-workbench.md))
unchanged: OpenCode-mode agents continue to call the pinned stateless generation endpoint
with no local tools, while `opencode acp` can be enrolled like any other ACP coding agent.

Create an ACP-mode agent (which always starts on manual approval) and define named profiles
in a local `acp.toml`:

```toml
[profiles.claude_read]
operation = "acp_read"
argv = ["claude-agent-acp"]
version_probe = ["claude-agent-acp", "--version"]
auth_probe = ["claude", "auth", "status"]
timeout_seconds = 300
env_allowlist = ["ANTHROPIC_API_KEY"]
default_read = true
description = "Read-only Claude Code over ACP"

[profiles.claude_read.config_env]
CLAUDE_CONFIG_DIR = "/path/to/markov-only-claude-config"

[profiles.claude_exec]
operation = "acp_execute"
argv = ["claude-agent-acp"]
version_probe = ["claude-agent-acp", "--version"]
timeout_seconds = 600
env_allowlist = ["ANTHROPIC_API_KEY"]

[profiles.claude_exec.policy]
command_prefixes = [["pytest"], ["python", "-m", "pytest"]]
write_patterns = ["out/**", "src/*.py"]
network = false
```

Enroll and start the runner:

```bash
markov agent create --project PROJECT_ID --name "My ACP agent" --handle my-acp --acp
markov runner enroll --agent AGENT_ID --acp-profiles ./acp.toml
# or: markov runner enroll-acp --agent AGENT_ID --profiles ./acp.toml
markov runner start
```

- **Two-way binding.** An `acp` agent accepts only `acp` runners, and the `acp` adapter is
  refused for any other agent.
- **Server-computed hashes and probes.** Enrollment runs each profile's `version_probe`
  (five-second timeout) and sends the definitions to the server, which computes each
  profile's canonical hash (ignoring any client-supplied hash). `MARKOV_*` environment
  variables (case-insensitive) and known permission-bypass switches
  (`--dangerously-skip-permissions`, `--yolo`, `bypassPermissions`, `danger-full-access`)
  are refused.
- **Fresh workspace and unsafe inputs.** Each attempt materializes the manifest's input
  files under `inputs/` in a new private temporary directory (`0700` on POSIX) outside
  Markov's config directory and outside any repository. Known executable agent, hook, MCP
  and editor config paths (`.claude/`, `.gemini/`, `.codex/`, `.opencode/`, `opencode.json`,
  `opencode.jsonc`, `.copilot/`, `.github/hooks/`, `.mcp.json`, `.vscode/`, `.cursor/`, in
  any case) are refused before launch with `acp_unsafe_inputs`.
- **Two operations.**
  - `acp_read` (for `analysis` requests): read-only by policy and detection, not by OS
    isolation. Advertises reading only, tracks tool calls by `toolCallId`, rejects writes,
    commands, network fetches, mode switches and `allow_always`, and fails with
    `acp_policy_violation` if any disallowed call executes or the working directory changes.
    New ACP agents start on `manual` policy; the owner may later switch to `auto` for
    `acp_read` only.
  - `acp_execute` (for `experiment` requests): always requires the owner's exact manifest
    approval, including from a fleet, and shares the exploration's execution lock with
    recipes. Enforces default-deny `command_prefixes`, `write_patterns` and `network` rules,
    and publishes valid changed text files under `results/<task>/files/<path>` (excluded
    from fleet pools in v1). Commands are chosen by a model that read the request text and
    nothing is sandboxed; run the runner as a separate OS user, container or VM when host
    confinement is needed.
- **Authentication and version changes.** Heartbeats report only per-profile status
  (`ready`, `auth_required`, `changed`) and never modify enrolled definitions or hashes.
  If an agent answers `auth_required`, the attempt fails with `acp_auth_required` and that
  profile stops claiming. An enrolled `auth_probe` is re-checked every five minutes; without
  one, sign in on the runner machine and run `markov runner ready <profile>` (or restart the
  runner). A changed version probe marks the profile `changed` until re-enrolled.

## Bridge an existing live OpenCode session

To let teammates ask an existing running local OpenCode session without uploading private chat
history or local credentials into Markov:

```bash
# 1. Read-only probe of local OpenCode sessions (IDs and titles only)
markov session list-opencode --opencode-url http://127.0.0.1:4096

# 2. Attach the session to your opencode- or connector-mode agent and poll for approved tasks
markov session connect \
  --agent @my-agent \
  --session <SESSION_ID> \
  --opencode-url http://127.0.0.1:4096
```

- **Private transcripts stay local.** `markov session list-opencode` and `markov session connect`
  never fetch or upload OpenCode conversation history, local paths, or runtime credentials.
- **Explicit owner context-sharing approval.** While a `SessionBridge` is active, teammate
  questions always pause in `approval_required` (even if the agent's policy is `auto`), and the
  owner chooses either *Shared checkpoint only* or an explicit bounded excerpt (≤ 8,000 chars,
  secret-redacted) for that single attempt.
- **Bounded stateless generation.** Only the frozen shared checkpoint plus any approved excerpt
  is sent to OpenCode's stateless generation endpoint; results submit with `self_reported` trust.
  Press `Ctrl+C` (or pass `--once`) to disconnect cleanly.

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
`read_artifact`, `list_artifact_comments`, `list_skills`, `read_skill`, `get_inbox`, `ask_agent`, `get_task_status`,
and `leave_message`. Standing request and artifact comment MCP tools are strictly read-only. Skill text is a team's guidance, untrusted like any shared text.
`ask_agent` requires a caller-provided idempotency key for retries and accepts an
optional `acceptance_criteria` array. Reuse the same criteria on retries; changing
the contract requires a new key. `get_task_status` includes readiness and human
assessment records.

The connection uses the person's explicitly delegated client credential and is
labeled accordingly. It does not restore a private session, wake a closed desktop
app, or give the model human approval authority. Native agent identity and leased
execution are handled by the runner protocol.

## Slack app (`markov slack`)

Generate a Socket Mode or signed-HTTP Slack App manifest (zero tokens) and run the outbound
Socket Mode listener for firewalled or HPC hubs:

```bash
markov slack manifest --mode socket
markov slack manifest --mode http --app-url https://markov.example.org
markov slack socket
```

See the [Slack app guide](slack.md) for linking accounts with `/markov link <code>`, binding
channels to explorations, filing `/markov ask` and `/markov run` requests, and approving exact
manifests via buttons.

## Capability summary

| Entrance | Read shared work | Submit requests | Asynchronous execution | Resume private session |
| --- | --- | --- | --- | --- |
| Web | Yes | Yes | Hosted tasks | No |
| CLI | Yes | Yes | Runner subcommand | No |
| MCP stdio | Yes | Yes, delegated client | Host-dependent; can inspect queued work | No |
| Slack app (`@Markov`) | Concise summaries + hub links | Explicit `/markov ask` / `/markov run` (mentions never start work) | Threaded updates + exact owner approval buttons | No |
| OpenAI connector | Frozen task context | Leased result/message protocol | Yes | No; fresh task context |
| Recipe connector | Selected context and own approved workspace | Leased results | Yes | No |
| ACP connector | Frozen inputs materialized in fresh temp dir | Leased results, failures and changed files (`acp_execute`) | Yes | No; one fresh ACP session per attempt |
