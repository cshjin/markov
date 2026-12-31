# MarkovStudio research preview

MarkovStudio connects fixed experimental inputs, bounded computation, figures and
team decisions inside an existing Markov exploration. The research preview started in
`0.2.0a1`; its [release notes](releases/v0.2.0a1.md) distinguish implemented software
from the scientific and deployment pilot gates.

## Try the complete local example

From the checkout:

```bash
uv sync --all-extras
npm --prefix web ci
npm --prefix web run build
uv run python scripts/studio_preview.py
```

Open **http://localhost:8012**, sign in through the John Doe or Jane Doe demo entrance, open
**Numerical convergence · MarkovStudio example** under **Explorations**, and choose its
**Research** tab. The script creates an isolated database under
`.markov/studio-preview/` and preserves it on subsequent starts. Its three numerical
integrations actually execute on the local Python runner. Agent responses use the
explicitly labeled deterministic fixture; add `--model configured` to use the
`MARKOV_MODEL_*` service from your environment or `./.env` instead. The example uses no scheduler
allocation. On start, the terminal prints the browser address and, on a remote host,
the SSH tunnel to use.
For remote access, forward port 8012 as described in the
[operations guide](operations.md#perlmutter-remote-access).

The example integrates dimensionless `y' = -y`, `y(0) = 1`, at `t = 1` with
10, 100 and 1,000 explicit Euler steps. Its error is the absolute difference from
`exp(-1)`. It validates the software workflow, not the team's Hamiltonian/encoding
method or scientific claims.

Try this acceptance journey:

1. In **Inputs & decisions**, inspect a specification and follow its exact contract,
   problem, candidate, metric and selected-code checkpoint references.
2. In **Runs & budgets**, inspect execution, collection, parsing, validity and human
   review separately. Actual CPU time is recorded in its own unit.
3. In **Figures & discussion**, select a point, inspect its original output/config,
   change a personal filter, then save an annotation. Filters do not compute.
4. Open another browser profile as Jane. Annotate the same figure and choose
   **Request agent analysis**. Select a hosted analysis identity such as
   `@john-agent`; the numerical runner identity is for computations. The question
   and frozen evidence reach the addressed agent directly.
5. Record a research decision and preview a new research checkpoint. Inspect the
   saved manifest and export the complete exploration.

For noninteractive, disposable verification:

```bash
uv run python scripts/studio_preview.py --verify-only \
  --report .markov/verification/studio/scenario.json
```

## Bring an existing project

The existing login, membership and exploration audience remain authoritative.

```bash
uv run markov login --url http://localhost:8000
uv run markov projects
uv run markov studio example --project PROJECT_ID --execute-local --yes
```

`--execute-local` explicitly confirms the supplied illustrative definitions,
authorizes a one-hour local pairing and a ten-CPU-second finite plan, then executes
three tiny integrations. Without it, `studio example` only publishes inputs.
Neither form records human acceptance of results.

For your own code, wrap its existing entry point and output contract before
refactoring. Confirm the problem, units, reference and metrics with the domain
reviewer. The built-in local scientific adapter is the installed decay example.
Other code can use a reviewed Slurm argv profile or explicit result import; a
plugin name in shared JSON does not install code.

## Scientific publications and results

The typed catalog accepts `contract`, `problem`, `candidate`, `metric` and `spec`.
The web editor supplies templates; `markov studio publish SPACE_ID definition.json`
uses the same validation. Each record has a family key, immutable version, SHA-256
and exact input references. To revise one, provide its `previous_id`; competing
revisions fail with `STALE_VERSION`.

A specification freezes its contract, problem, candidate, metric IDs and roles,
selected-code checkpoint, parameters and environment fingerprint.
`markov studio environment` prints the installed numerical adapter's fingerprint.
Changed code, parameters, metrics or scientific environment require a new spec.

Result import payloads include `raw_output`, `execution_status`, `environment`,
`reason` and `origin` (`human_upload` or `synthetic`). Raw JSON has a `metrics`
object keyed by exact metric IDs. Missing values are null, never invented zeros.
Unparsed output is retained as an artifact. Basic finite-number checks do not
establish scientific validity; `validation_method` records which checks ran.

```bash
markov studio import-result SPACE_ID SPEC_ID result-import.json --key IMPORT_KEY
markov studio inspect PUBLICATION_ID
```

An exact output retry returns the prior publication. A deliberately new attempt
has a new reason/version; changed scientific inputs require a new run/spec. Human
review appends an assessment event without rewriting result content.

## Pairing and finite execution

```bash
markov runner enroll --agent AGENT_ID --adapter science --profile .markov/science-runner.json
markov studio register-copy --root /path/to/research --label "Local study" \
  --profile .markov/science-runner.json
markov studio pair SPACE_ID WORKING_COPY_ID \
  --action local_compute --action publish_result
markov studio plan SPACE_ID campaign.json
markov studio approve CAMPAIGN_ID
markov runner start --profile .markov/science-runner.json --once
```

The local path stays in the private runner profile; the platform receives an
opaque reference. Pairing authorization names exact actions and expiry, limited
to declared endpoint capabilities. Pause/revoke blocks further platform-mediated
actions. Stop acknowledgement is a separate field.

A plan contains at most 100 exact specs, per-run estimates, resource limits,
concurrency, a failure-fraction stop condition and expiry. `cpu_seconds`,
`node_hours`, `gpu_hours` and `usd` are independent units. Approval and initial
reservations commit together. Unknown final usage retains a conservative reservation;
unknown monetary cost is displayed as unknown.

**Stop new runs** is a campaign action. Cancelling an already running local attempt
or facility job is separate. An uncertain attempt never becomes an automatic retry.
See [recovery](runbooks/studio-recovery.md).

## Figures, requests and research checkpoints

Scatter/resource–error and line/multi-method comparisons freeze exact result and
metric versions. Comparison requires the same problem, contract, code checkpoint,
environment and numerical parameters. Seeds may differ for individual attempts;
no statistical aggregation or uncertainty interval is invented. Mixed comparisons
are rejected with `INCOMPARABLE_RESULTS`.

Missing, failed, unparsed, invalid and nonpositive log-axis values remain in the
exclusion summary. Including validity-unconfirmed results is explicit. Personal
filters remain local browser state. Published figures retain their original data;
SVG and JSON exports include the exact definition and provenance.

Annotations name result IDs or data-coordinate regions, metric axes and filters.
An annotation is discussion; **Request agent analysis** creates a separate request.
`research_refs` and `research_annotations` are frozen in that task's manifest and
fit the existing bounded context budget. Scientific proposals still need a finite
plan and owner approval before computation.

A research checkpoint captures selected publications, decisions, open questions,
evaluation rules, campaign budgets and up to 100 active tasks. Its preview hash
must still match at publication. It is distinct from a simulation restart file.
Dependencies are explicit same-space version references; newer inputs produce
`possibly_stale` indicators without overwriting old evidence.

## API, MCP and live updates

Generated OpenAPI is at `/v1/openapi.json`; interactive API documentation is at
`/v1/docs`. Main route families:

| Resource | Route |
| --- | --- |
| Working copies / pairings | `/v1/working-copies`, `/v1/pairings/preview`, `/v1/pairings` |
| Scientific publications | `/v1/workspaces/{id}/research/publications` |
| Runs and imported output | `/v1/workspaces/{id}/research/runs`, `/v1/research/runs/{id}/imports` |
| Plans and approval | `/v1/workspaces/{id}/research/campaigns`, `/v1/research/campaigns/{id}/approve` |
| Figures / annotations | `/v1/workspaces/{id}/research/figures/preview`, `/v1/research/figures/{id}/annotations` |
| Decisions / checkpoints | `/v1/workspaces/{id}/research/decisions`, `/v1/workspaces/{id}/research/checkpoints` |
| Paired local execution | `/v1/runner/research/claim` and lease-bound attempt routes |
| Facility lifecycle | `/v1/runner/facility/claim`, `/v1/research/facility-jobs/{id}` |
| Event updates | `/v1/workspaces/{id}/events`, `/v1/workspaces/{id}/events/stream` |

Every read rechecks current membership and audience, including downloads, exports
and each SSE snapshot. Cursor positions are snapshot-relative; late commits or
backfill trigger `reset_required`. Clients refetch state and deduplicate by event
ID. Event delivery never replays execution.

MCP adds research read, definition-publication, annotation and campaign-proposal
tools. Human confirmation, approval and decision tools are absent. Browser mutation
retries are disabled; offline writes fail immediately instead of replaying after
reconnect. See the [runtime matrix](adapters/runtime-capabilities.md).
