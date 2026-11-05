# Collaboration evaluation

Evaluate the same concrete workflow each time: an unpushed exploration, selected
publication, a colleague's direct request, bounded execution, explicit evidence,
human assessment and a versioned follow-up. Passing a contract test and improving
a real team's productivity are different observations.

## Run the engineering scenarios

```bash
uv sync --all-extras
uv run python scripts/evaluate_collaboration.py
```

Choose a subset or an empty report directory when needed:

```bash
uv run python scripts/evaluate_collaboration.py \
  --scenario C-01 --scenario C-03 --output .markov/my-evaluation
```

The runner uses temporary SQLite databases, fictional participants, a deterministic
model, actual local Git capture, HTTP/MCP transport and a real recipe subprocess.
Inherited `MARKOV_*` settings and pytest option overrides are removed; dotenv loading
is disabled before ASGI import, including Pydantic settings. `PYTHON_DOTENV_DISABLED`
uses python-dotenv's truthy values (`1`, `true`, `t`, `yes`, `y`, case-insensitive);
ordinary environment variables and explicit settings still work. The runner creates
no real-model calls. Temporary fixtures are removed; JSON,
JUnit and per-scenario logs are retained in the output directory.

| Scenario | Contract | Requirement IDs |
| --- | --- | --- |
| C-01 | Selected unpushed files → direct work → offline/reconnect → authorized failing recipe → review → follow-up checkpoint | H-03-A, H-02-F |
| C-02 | Bounded criteria, immutable/idempotent handoff, review permissions, append-only assessments, CLI/Fleet/human continuation | H-01-A–E |
| C-03 | Read-only readiness, audience filtering, pause/approval/capability, competing claims and uncertain execution | H-02-A–D |
| C-04 | Real connector/MCP transport, nullable metrics, source trust and validation outcome | H-01-C, H-02-E–F |

Selectors are maintained in `scripts/evaluate_collaboration.py`. The browser suite
additionally verifies H-01-F and H-02-E through rendered controls, a mobile viewport
and an automated accessibility scan. The corresponding work is tracked in
[#19](https://github.com/cshjin/markov/issues/19),
[#20](https://github.com/cshjin/markov/issues/20) and
[#18](https://github.com/cshjin/markov/issues/18).

## Interpret the report

`report.json` includes:

- `schema_version`, timestamps, source `revision.commit` and `revision.dirty`.
- `evidence_mode: deterministic_contract` and `real_model_calls: 0`.
- Python/platform/database, each exact command, selectors and requirement IDs.
- Per-scenario passed, failed, skipped, error and total test counts; JUnit/log paths.
- Harness wall-clock duration. This is not request latency or model performance.
- `human_collaboration_metrics: null` until a separate human trial measures them.

The command exits zero only when every selected scenario runs cases and passes all
of them. The report preserves the highest-severity scenario outcome: `error`,
`failed`, `incomplete`, then `passed`. A skipped test yields `incomplete`; collection errors, crashes, timeouts,
missing reports and zero cases cannot pass. An existing nonempty report directory
is rejected so old evidence cannot be mistaken for a new run. A dirty revision
means the run includes local changes beyond the commit ID.

Use [real-service verification](testing.md#real-service-verification) to check an
explicitly configured model and runner. Retain the model, exact inputs, prompts and
observable output provenance needed to interpret that run separately.

## Compare the unpushed-handoff workflow

Use a shareable fixture project with a committed baseline, a modified tracked file,
one selected untracked note and a clearly fictional private file that is not selected.
Assign one person as exploration/runner owner and the other as requester/reviewer.

1. Publish only the selected content; inspect the audience and exact versions.
2. Have the colleague address the owner's agent directly, with observable criteria.
3. Stop the runner before the request; inspect the retained queue and next action.
4. Reconnect and inspect the actual task inputs, source citations and result.
5. Request a named experiment; inspect exact approval and deliberately fail a check.
6. Determine whether the UI distinguishes execution success, failed validation,
   self-report, reproduction and human acceptance.
7. Request changes, then continue using the specific result and feedback.
8. Narrow the audience and attempt reads, searches, exports and new execution using
   the removed participant. Retain both permitted and denied observations.

For OpenAgents, Multica and AgentSpace, record the same actions and any unsupported
steps. For TeamAI, separately test whether versioned team rules can be used as a
selected input; its asset-sharing workflow is a complementary comparison.

Record each product's tested release/commit, date, runtime, model, deployment
commands, configuration and license source. Classify each step as `observed`,
`unsupported`, `blocked` or `not_tested`, with a log/screenshot and a concrete reason.
Use the license of the exact tested revision; public descriptions are research
inputs rather than observed behavior. The external trial is tracked in
[#21](https://github.com/cshjin/markov/issues/21).

### Preserve the tested profile

Record the human-facing client, authentication mode, execution adapter and model
separately. A native API exercised by a scripted client establishes that API's
behavior. A provider name in a registration payload does not establish that the
provider's CLI ran. Include any driver-side filename mapping, context selection
or evidence formatting in the record.

For the version-change probe, retain the original request, publish a changed file
before reconnecting, and inspect what the product actually delivers. Save the
native task/event references and download the referenced bytes before preparing
the model or command input. If the native task instead fetches current issue or
document state, record that read and its versions. Hashing the driver's copy
documents an observation; it does not establish native input freezing.

Use `observed` for an exercised operation and record its outcome separately,
including rejection or an unexpected result. Use `unsupported` only with evidence
that the particular operation is unavailable in the tested profile; `blocked`
identifies a missing prerequisite, and `not_tested` identifies an unexercised step.
An API status transition, a posted review comment and a version-bound human
assessment require separate observations. Preserve failed driver attempts with
their cause so a harness error does not become a product limitation.

## Paired team trial

Run at least three paired, comparable explorations with two real participants.
Compare the team's manual relay workflow with the platform workflow. Alternate
the order, and record model, environment, task difficulty and prior familiarity.

| Measure | Operational definition |
| --- | --- |
| Manual relays | Human copy/paste or re-telling required to move work between participants/agents |
| Context-repair turns | Requests to resupply background that was already available in the selected shared material |
| Time to usable result | Wall time from explicit request until the requester first finds the stated criteria satisfied |
| Rework | Repeated work caused by missing context, stale inputs or misunderstood evidence |
| Evidence interpretation errors | Treating another version, self-report or human approval as independent verification |

Record per-task observations and unknowns, including failures and blocked steps.
Preregister the initial decision target: at least a 50% reduction in paired-median
manual relays and zero version/evidence interpretation errors in the Markov
condition. Report baseline errors separately and preserve per-pair differences. Compare absolute
counts when the baseline is zero; do not divide by zero. Report individual pairs
and the small sample size, rather than claim statistical significance.

Conclude with a `continue`, `narrow` or `stop` decision and one prioritized missing
capability. This trial supplies product evidence; automated regression output does
not fill unobserved human or competitor measurements.

Use the [paired-trial run sheet](paired-trial.md) to preregister participants,
counterbalanced task variants, condition order and the event-level measurement
record before the first human run.
