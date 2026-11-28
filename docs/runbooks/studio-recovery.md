# Research upgrade and recovery

## Upgrade and rollback boundaries

The preview adds working-copy/pairing, scientific publication/confirmation,
run/attempt, campaign/reservation, annotation and facility-job tables. One
default-empty JSON column is added to runners, and one scoped event index is added.
Existing records are retained and receive no new scientific validity or authority.

1. Take a consistent database backup and preserve private runner profiles, result
   outboxes and facility operation journals separately.
2. Stop writers, update the desired worktree, install locked dependencies and build
   the web app. Run `uv run markov migrate` against the intended database only.
3. Verify login, an old checkpoint, a research publication, reservation totals and
   pending facility operations.

The original checkout and `studio/v0.2` worktree can use separate database paths.
The isolated preview uses `.markov/studio-preview/` inside the selected checkout.

Revert code in reverse dependency order. Preserve the new migration history when
retaining the upgraded database: an older checkout cannot automatically migrate an
Alembic revision it does not know. `create_app(migrate=False)` can read compatible
original tables for controlled recovery, but assess compatibility before restoring
writes. Restoring a pre-upgrade backup into a **new** database path is the reproducible
full rollback. Dropping research tables is not a data-preserving rollback.

Migration tests upgrade a populated revision-0003 database, compare metadata and
foreign keys, and downgrade only the empty research extension while preserving
old records. Separate backup tests restore populated research publications,
artifacts, pairings and budget state.

## Local runner disconnected after computing

Inspect the endpoint's private `research-outbox/` record before taking further
action. `markov runner start --profile .markov/science-runner.json --once` retries stored uploads
first. It never recomputes to reconstruct an upload. Current credentials, pairing,
attempt and epoch still apply.

When a stop is observed after computation returns, actual output is retained under
`research-stopped/`; publication cancellation records an explicit explanation.
Expired/revoked authority can require human reconciliation instead of late publication.

```bash
markov studio reconcile RUN_ID --outcome failed \
  --note "Observed local process/output evidence and the confirmed outcome."
```

Create a new explicitly approved plan for another computation. Changed scientific
inputs require a new specification.

## Facility submission or cancellation is uncertain

Preserve the operation ID, server action hash, private `submission-intent.json`,
staged input and any `submission-result.json`. Query the facility using the
operation comment and account/cluster. A job number alone can be reused.

The monitor never reruns `sbatch` for ambiguous intent. Delayed/unavailable
accounting stays unknown. Cancel requests wait for observation or explicitly
attributed owner reconciliation. If pairing/site credentials are revoked, use
the facility's direct tools to control an existing job as appropriate.

```bash
markov studio facility-monitor --profile .markov/slurm-runner.json --once
markov studio reconcile JOB_RECORD_ID --facility --outcome cancelled \
  --note "Facility evidence establishing cancellation and the operation reference."
```

Owner reconciliation is not reclassified as scheduler observation. Unknown usage
retains reservations. Previously observed usage cannot be silently decreased by a
later report. Stopping a campaign blocks new runs; it does not cancel submitted jobs.

## Stale sources, parse failures and exports

- `STALE_VERSION`: inspect latest scope/input and create a fresh exact preview.
  Old input use requires explicit acknowledgement in a new plan.
- `INPUT_INTEGRITY_ERROR`: stop execution and compare content with a known backup;
  do not rewrite a hash to conceal corruption.
- Missing output/parser failure: retain the original bundle, inspect its collection
  and parsing fields, then create an explicit new attempt/spec.
- Event `reset_required`: refetch authoritative state; never replay effects.

Exploration export schema `1.1` includes complete research publication history,
confirmations, pairing metadata, campaign plans, reservations, runs/attempts,
facility records, annotations and raw artifacts. It contains no local path map or
runner token. Per-publication JSON and figure SVG/JSON downloads use the same
current audience checks.
