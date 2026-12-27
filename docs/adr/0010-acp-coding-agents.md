# Coding agents through ACP: read-only by default, execution only by exact approval

Status: proposed. Implementation of [#60](https://github.com/cshjin/markov/issues/60)
waits for this record to be accepted. It extends
[ADR 0002](0002-explicit-execution-boundaries.md) and leaves the OpenCode contract of
[ADR 0006](0006-opencode-native-workbench.md) unchanged.

Teams already work in Claude Code, Codex, Gemini CLI, OpenCode and Copilot. A Markov
runner can call an OpenAI-compatible model with no tools (shared-context analysis), run
an enrolled recipe with a fixed argv, or, through
[#45](https://github.com/cshjin/markov/issues/45), use OpenCode's stateless generation.
It cannot hand a frozen task to a tool-using coding agent and bring the result back with
honest provenance. The [Agent Client Protocol](https://agentclientprotocol.com) (ACP) is
JSON-RPC over stdio, spoken by `opencode acp`, `gemini --acp`, `codex-acp`,
`claude-agent-acp` and many others, so one client adapter covers all of them.

ACP is a conversation protocol, not a security boundary. An agent *may* ask its client
for permission before a tool call (`session/request_permission`); it is not required
to, and it runs tools itself. In the protocol's own words, the session's root set
"confines shell commands only when a sandbox enforces it". Agents also load their own
configuration, hooks, instructions and MCP servers from the user's home and from the
directories they work in, before and outside any permission request. The decision
below is shaped by these facts. Nothing in it relies on an agent asking.

## Decision

Add a runner adapter, `acp`, that is the ACP client for one agent owner's runner.

### Enrollment

The owner enrolls named ACP profiles on the runner's computer. A profile holds:

- the exact argv, the version probe argv, and optionally an auth probe argv that exits
  zero only when the agent is signed in;
- `timeout_seconds`, at most 900 as for recipes;
- an allowlist of environment variable names. Names starting with `MARKOV_`, compared
  without regard to case, are refused at enrollment and again at launch;
- the configuration directory variables the profile sets (for example
  `CLAUDE_CONFIG_DIR`, `CODEX_HOME` or `XDG_CONFIG_HOME`), so the agent can run with a
  configuration dedicated to Markov rather than the owner's everyday one;
- whether it is the runner's default `acp_read` profile (at most one);
- for `acp_execute` only, its policy rules (below).

The version probe runs with a five-second timeout, fails on a non-zero exit, and its
trimmed standard output is what counts.

Full profile definitions go to the server only at enrollment, which needs the owner's
one-use enrollment token, as recipes do. The server computes each profile's hash from
the canonical definition and the probe output; it does not take a hash from the runner.
Re-enrolling is the only way to change a profile, and it creates a new hash for new
tasks. Request text never selects or changes a command.

Profiles whose argv contains a known permission-bypass switch (for example
`--dangerously-skip-permissions`, `--yolo`, `bypassPermissions` or
`danger-full-access`) are refused; this list is best effort, not a guarantee.

**Heartbeats.** A heartbeat reports only each profile's status: `ready`,
`auth_required` or `changed`. Before claiming, the runner re-runs the probe and
recomputes the hash. A difference makes the profile `changed` and stops its claims;
it never fails one task after another. The server offers a runner only tasks whose
profile is `ready`. Queued tasks for any other profile show a readiness reason: sign in
on that computer, or re-enroll the agent.

### Server and manifest contract

- **Agents and runners.** An agent with `execution_mode: "acp"` accepts only runners
  enrolled with the `acp` adapter, and the `acp` adapter is refused for any other
  agent. It starts with `policy: "manual"` whatever the
  request to create it says, so its owner approves each task's exact manifest. The
  owner may later switch it to automatic acceptance for `acp_read` only, with the
  warning that it runs a tool-using program on their computer whenever someone in the
  exploration asks.
- **Operations.** There are two task operations, `acp_read` for analysis and
  `acp_execute` for experiments. Requests and fleet delegations gain an optional
  `acp_profile`:
  - an `acp_read` request may name a runner (`runner_id` is accepted for ACP analysis)
    and a profile. Without a runner it takes the agent's only active ACP runner whose
    default read profile is `ready`; with none or several, it is refused with `422`
    asking for a runner. Profile names are resolved on the chosen runner;
  - an `acp_execute` request names its runner and profile.

  Either way the manifest freezes the runner, the profile's name and hash, and for
  `acp_execute` its policy rules. With no active runner or profile to freeze, the
  request is refused with `422 CAPABILITY_UNAVAILABLE`.
- **Answers that continue a task.** They keep the earlier task's runner and profile only
  when that task was `acp_read` and both are still active and `ready`. Otherwise the
  continuation takes the default read profile as above. If there is none, the answer is
  recorded and no continuation is filed, with a notice; the answer is never rolled back.
- **Approval.** `acp_execute` always needs approval, including from a fleet, as recipe
  runs do. The approval panel shows:
  - the operation, the argv, the environment names and the policy rules;
  - the files that will be materialized;
  - the skills, with imported ones marked;
  - the warning below.

  Today the panel says "This grants no local filesystem or shell access" for every
  operation except recipes, and the task drawer labels anything not validated as
  "Analysis only"; neither may appear for ACP tasks.
- **Skills and serialization.** Skills ([#58](https://github.com/cshjin/markov/issues/58))
  reach both operations as text in the prompt, imported ones marked as somebody else's
  text. `acp_execute` shares the exploration's execution lock with recipe runs.

### One fresh session per attempt

On claim, the runner creates a new working directory in the system's temporary
location, outside Markov's configuration directory and outside any repository, so no
parent directory holds configuration an agent could find by walking upwards. On POSIX
the directory has mode `0700`; on Windows it gets an ACL for the runner's user only.

**Inputs.** All of the manifest's input files are fetched in full through a new runner
route, `GET /v1/tasks/{id}/attempts/{attempt}/inputs/{artifact_id}?epoch=`:
- the checkpoint's files;
- the result files of a source task or a fleet's context pool.

Like the context route, it checks the attempt's epoch and lease and serves only
artifacts the manifest lists, unaffected by the prompt's `context_max_chars` budget.
The manifest freezes the input limit, twice `max_checkpoint_bytes`, and the runner
stops at it and fails the attempt with `acp_inputs_too_large`. Each file is checked against its frozen hash and written
through the checkpoint path rules (no `..`, no symlinks) under `inputs/`.

**Prompt-only material.** Everything that is not a file goes into the prompt only:
earlier results' summaries, research references and annotations, and carried
objections. The manifest is written to `.markov/manifest.json`, a path no checkpoint
can contain, and is excluded from change detection.

**Unsafe inputs.** Before launching, the runner refuses inputs that agents treat as
executable configuration, wherever they appear and compared without regard to case,
since macOS and Windows file systems ignore it. The attempt fails with
`acp_unsafe_inputs`, naming the paths, and nothing runs. The list:
- agent settings and hooks: `.claude/`, `.gemini/`, `.codex/`, `.opencode/`,
  `opencode.json`, `opencode.jsonc`, `.copilot/` and `.github/hooks/`;
- MCP definitions: `.mcp.json`;
- editor configuration: `.vscode/` and `.cursor/`.

The list is maintained with the supported agents and is not a guarantee.

Instruction files such as `AGENTS.md` or `CLAUDE.md` are text like any other input.
Because inputs live under `inputs/`, none of them is at the session's root, but an
agent that reads inside `inputs/` may still take a nested one as instructions. The
prompt-injection analysis below covers that.

**Session.** The runner calls `initialize` and `session/new` with the working directory
as `cwd`, no additional roots and no MCP servers. Markov never calls `session/load` or
`session/resume`, and it closes the session when the agent supports `session/close`.
Nothing about the session is stored on the server. The directory is deleted when the
attempt ends, including after a lost lease.

### Prompt

The runner renders the manifest as the first user turn of `session/prompt`, within the
manifest's budgets. It covers:
- the goal, acceptance criteria and decisions;
- human responses, skills and carried objections
  ([#59](https://github.com/cshjin/markov/issues/59));
- the output contract, which asks the agent to cite inputs by their manifest paths
  rather than under `inputs/`.

It does not override the agent's system prompt.

### Two operation profiles

Both operations share these rules:
- **Handlers.** `fs/read_text_file`, and `fs/write_text_file` where it is offered,
  resolve the path inside the root without following symlinks or junctions, with a size
  cap. Nothing under `.markov/` can be written.
- **Allowed in both.** `read` and `search` calls whose locations are present and inside
  the root and whose raw input names no path outside it, and `think`.
- **Permissions.** No `allow_always` option is ever selected, and `switch_mode` and
  `other` are rejected.
- **Tracking.** Each tool call is tracked by `toolCallId`. A call that reaches
  `in_progress` or `completed` without an allow decision for that id is a violation
  when it is one of:
  - any `execute`, `edit`, `delete`, `move` or `fetch` call, so a command, change or
    request the agent runs without asking, or after a rejection, fails the attempt;
  - a kind the operation rejects;
  - a `read` or `search` whose locations are missing or point outside the root, or
    whose raw input names a path outside it.

  A call that stays `pending`, or ends `failed` or `cancelled` after a rejection, is an
  agent respecting the policy.
- **Violations.** On a violation the runner sends `session/cancel`, stops the process
  tree at once and fails the attempt with `acp_policy_violation`, keeping the redacted
  transcript as evidence.

**`acp_read`, for analysis.**
- **Capabilities.** The client advertises reading only: no `fs/write_text_file` and no
  terminals, and it rejects either if an agent calls it anyway.
- **Allowed.** Nothing beyond the reads and `think` allowed in both operations.
- **End of session.** A working directory that differs from its starting hash when the
  session ends is also a violation.

**`acp_execute`, for experiments.** The profile's policy rules are default-deny:

- **Commands.** An argv prefix list. The client advertises terminals and runs
  `terminal/create` requests itself, without a shell, in the root, with the allowlisted
  environment. Only a structured argv matching a prefix is run.
- **Agent-run commands.** For an `execute` permission request (a command the agent
  would run itself), the raw input is accepted as a structured argv. On POSIX hosts it
  may also be a single command string made only of letters, digits, spaces, quotes
  and `-_./=:,@+%`. Anything a shell would expand or chain is refused: `$`, `~`,
  globs, parentheses, braces, `;`, `&`, `|`, backticks, redirections, `\r` or newlines.
  The string is split with POSIX quoting rules and allowed only if it matches a prefix.
  On Windows, where `cmd.exe` and PowerShell follow other rules, only structured argv
  and the client's own terminals are accepted. The agent's shell still runs what it was
  allowed to; the prompt-injection section counts that as residual risk.
- **Writes.** Path patterns inside the root, applied to `fs/write_text_file`, to
  `edit`, `delete` and `move` permissions, and to the end-of-session comparison:
  changes outside the patterns are a violation and are not published.
- **Network.** On or off. On allows `fetch` when the agent asks; off rejects it. It
  cannot stop the agent's own connection to its model provider, or a connection the
  agent never reports.

The rules are part of the profile hash, frozen into the manifest, shown at approval and
re-checked at claim. Every task needs the owner's approval with a plain warning: the
commands are chosen by a model that read the request text, and nothing is sandboxed.
An agent can still run commands it never asks about; the policy governs what Markov
allows, not what an unconfined program can do.

Every permission request and the decision taken are recorded.

### Results

- **Transcript.** The runner keeps a bounded transcript: tool call kinds, statuses and
  locations relative to the root, with titles shortened and raw inputs and outputs left
  out beyond a small bound. It adds plan updates, the stop reason and usage when the
  agent reports them.
- **Redaction.** It is the one used for recipe output, plus the exact values of the
  profile's allowlisted variables that are at least eight characters long, also in
  their URL- and JSON-escaped forms, so short values such as `1` or `C` do not corrupt
  the text.
- **Answer.**
  - **Extraction.** The final answer is the text of the `agent_message_chunk` updates
    after the last tool call of the prompt turn, or all of them if no tool was called;
    thought chunks are dropped.
  - **Parsing.** It is parsed with the shared parser that accepts JSON with or without
    a fence or preamble. Prose falls back to an unstructured summary that says so in
    `unknowns`.
  - **Citations.** Each is checked against the frozen inputs as written, then with a
    leading `inputs/` removed, so a checkpoint path that really starts with `inputs/`
    still counts. Citations outside the inputs are dropped with a note.
  - **Stop reason.** Only `end_turn` publishes a result. `max_tokens`, `refusal`,
    `cancelled` or an empty answer fail the attempt, and nothing partial is published.
- **Changed files.** Under `acp_execute`, changed text files become result artifact
  versions under `results/<task>/files/<path>`, where `<path>` is relative to the
  working directory, so a follow-up never holds two versions of one path.
  - **Reading.** Each file is read with the same checks as recipe capture: no symlinks
    or junctions, regular files only, opened without following links, the checkpoint
    path rules, and no Git LFS pointers.
  - **Limits.** Paths may be at most 450 characters, so the stored path fits. Files are
    limited to 50, 256 KiB each and 4 MiB in total, must be UTF-8 without NUL, and are
    redacted.
  - **Left out.** Deletions, binary files and files over a limit are listed in
    `unknowns`.
  - **Result field.** The result gains an optional, bounded `files` field, omitted when
    empty like the objection ledger. The server validates and redacts it again, stores
    the files as artifacts and keeps only their paths and hashes in the task's result.
  - **Fleet pools** do not take these files in the first version.
- **Evidence.** It records `skills_included` and `omitted`, as other runners do. The
  server validates ACP evidence like recipe evidence, bounded and redacted
  recursively, redacts `unknowns`, and sets trust to `self_reported` whatever the
  runner sends. Validation stays `not_run` unless a recipe validates the outcome.

### Failures and readiness

`AttemptFailure` gains the reasons `acp_policy_violation`, `acp_unsafe_inputs`,
`acp_inputs_too_large` and `acp_auth_required`, and a bounded, server-redacted
`evidence` object stored as an evidence record.

The runner sends failures through its outbox, as it sends results, and drains the
outbox on start. The server makes a retry safe: it stores the failure's digest on the
attempt, returns the failed task for an identical retry and `409` for a different one,
as it does for results.

An agent that answers `auth_required` fails that attempt with `acp_auth_required`.
The profile becomes `auth_required` on the next heartbeat, so no further tasks are
claimed for it. The version probe cannot tell whether the agent is signed in, so it
never clears the state. A profile enrolled with an auth probe is checked again every
five minutes and becomes `ready` when the probe succeeds. Without one, the owner clears
it after signing in, by restarting the runner or with `markov runner ready <profile>`,
and `markov runner start` reports the state either way. Markov never relays an
interactive sign-in.

### Lifecycle

Lease heartbeats continue during the session. The task's `max_runtime_seconds` is the
profile's `timeout_seconds` plus 30 seconds, at most 1800, as for recipes, so the
cancel grace and the upload finish before the lease deadline.

Cancelling sends `session/cancel`, waits ten seconds, then stops the agent's process
tree: a new process group on POSIX, and a Job Object on Windows, where stopping the
parent alone would leave grandchildren running.

A lost lease goes to reconciliation and is never replayed. JSON-RPC messages are
newline-delimited and limited to 1 MiB each; a longer line ends the session as a
protocol failure. `markov runner start --stop-on-drift` applies as for other runners.

## Prompt injection

Every text a task carries can try to instruct the agent. That includes:
- the request body, checkpoint files and nested instruction files among them;
- decisions and human responses;
- imported skills, earlier results and objections.

An injected instruction would try to:
- run commands, or write or delete files;
- read outside the working directory: `~/.ssh`, cloud credentials, Markov's own
  `client.json` and `runner.json`;
- send data out, through `fetch` or MCP;
- switch to a mode with less oversight, or make a permission stick (`allow_always`);
- smuggle a link to a secret into a published file.

| Attempt | `acp_read` | `acp_execute` |
| --- | --- | --- |
| Run a command | Rejected when asked; failed when reported. An unreported command is not detected | A structured argv, or on POSIX a plain command string, matching the frozen prefixes after exact approval; anything else fails when reported. An unreported command is not prevented |
| Write, delete or move a file | Rejected when asked; changes inside the root are detected. Writes elsewhere are not | Only inside the frozen write patterns; other reported changes, and changes elsewhere in the root, fail the attempt. Unreported writes outside the root are not detected |
| Read outside the root | Rejected when asked; failed when reported. Not detected when not asked | Same |
| Send data out | Rejected when asked; a reported `fetch` fails the attempt | Only with network on; nothing prevents an unreported connection |
| Lower oversight or make a grant stick | Mode switches rejected; `allow_always` never chosen | Same |
| Plant agent configuration in a checkpoint | Known configuration paths, in any case, refuse the attempt before launch | Same |
| Publish a secret through a link | No files are published | Symlinks and junctions are refused when changed files are read |
| Reach Markov credentials | Never in the manifest or the environment. Files the OS user can read are not protected | Same |

What remains is everything an agent does without asking and without reporting it:
- reading a file outside the root;
- writing elsewhere on the computer;
- opening a network connection;
- obeying an instruction file it found inside `inputs/`;
- loading configuration from the owner's own home: global hooks, MCP servers and
  allow rules.

Markov cannot prevent or detect these from the protocol. A tool-using agent that runs as
the owner's OS user can read anything that user can read, including the Markov
credentials stored on that computer. The only real boundary is the host. An owner who
needs confinement runs the runner and the agent as a separate OS user, in a container
or in a virtual machine, with a dedicated agent configuration. So `acp_read` is
read-only by policy and by detection, not by isolation, and the profile is described
that way wherever it appears.

## Relation to ADR 0002

This adds a profile family to the owner-managed connector of ADR 0002, and changes two
of its boundaries on purpose:

- **`acp_execute` relaxes "remote text never becomes a shell string".** The agent
  chooses commands after reading request text. This is compensated by the owner's exact
  approval of the manifest and the frozen policy, and by the warning, but not removed.
- **`acp_read` launches a tool-using program.** It does so without an approval unless
  the owner keeps the agent on manual acceptance, which is the default.

The other rules stand: an executing task needs exact owner approval, output is
self-reported, and no stronger trust label is claimed until an isolated adapter
demonstrates its boundary. The OpenCode stateless generation contract of
[#45](https://github.com/cshjin/markov/issues/45) stays as it is; `opencode acp` is
simply one ACP agent among others.

## Not decided here

Running agents on the server, steering a running attempt, resuming private sessions,
passing MCP servers through, choosing a model per seat, and an isolated adapter that
would earn a stronger trust label. Each would need its own record.
