# Operations and deployment

## Local profile

```bash
uv sync --all-extras
uv run markov up --demo
```

`up` creates `.env` if absent, applies Alembic migrations, optionally seeds the
example team, builds the frontend if necessary, and starts a single-origin app at
`http://127.0.0.1:8000`. It needs user-owned Python/uv and Node, not sudo or Docker.

For ordinary restarts, use `uv run markov serve`. Demo mode is an explicit,
passwordless entrance to fictional accounts. Create real accounts and turn it off
with `uv run markov up --no-demo` (`MARKOV_DEMO_ENABLED=false`) for a real team instance.

Configuration is documented inline in [`.env.example`](https://github.com/cshjin/markov/blob/main/.env.example).
Environment variables override `.env`. Keep `.env`, `.markov/`, client profiles,
and database backups outside Git tracking.

## Perlmutter / remote access

The model endpoint is `http://localhost:11445/v1` **on the machine running the API
or connector**. A different node or laptop does not inherit that listener.

Keep the API on loopback and forward it over SSH. You rarely need to work the tunnel
out yourself: when `markov serve` or `markov up` starts in an SSH session or a Slurm
job, it prints the exact command for that host. On NERSC it jumps through
`perlmutter.nersc.gov` to the node the server runs on.

When the API is running on the same host as your SSH session:

```bash
ssh -N -L 8000:127.0.0.1:8000 USER@SERVER
```

If it is on an internal Perlmutter node, tunnel all the way to that node:

```bash
ssh -J USER@perlmutter.nersc.gov -N \
  -L 8000:127.0.0.1:8000 USER@EXACT_NODE_HOSTNAME
```

Run `hostname -f` beside the API to get `EXACT_NODE_HOSTNAME`. Open
`http://localhost:8000` on your computer. This avoids relying on the load-balanced
login name returning to the same machine.

Login and compute nodes are shared, so port 8000 may already be taken. `serve` and
`up` check before starting and suggest a free port; pass it with `--port` (or set
`MARKOV_PORT`) and use the same number on both sides of the tunnel. With the local
loopback profile, the browser origins and device-login links follow the served port
while `MARKOV_APP_URL` is the shipped `http://localhost:8000` or names the configured
port. Another loopback address, such as a local proxy, is kept, and the startup message
points out when it differs from the served port. An instance with a non-loopback
`MARKOV_APP_URL` keeps its configured origins exactly.

Loopback is private to the machine, not to you: other people logged in to a shared node
can reach the server. There, keep the demo entrance off (`uv run markov up --no-demo`)
and set `MARKOV_ALLOW_REGISTRATION=false` once your team has accounts; existing
accounts can still accept invitations. `serve` prints both reminders when it runs in an
SSH session or a Slurm job.

The preview lives for the lifetime of its process/node allocation. Long-lived
hosting belongs on a service-appropriate host. Scratch is useful for development
but is purgeable; put durable data and backups on an appropriate persistent volume.
The standard preview submits no Slurm allocation or GPU job. The experimental
facility connector processes explicitly approved jobs only when its operator enables
`--allow-submit`; see the [facility guide](facilities/compatibility-matrix.md).

For a browser test on a host without sudo:

```bash
# From web/
PLAYWRIGHT_BROWSERS_PATH=/tmp/opencode/markov-browsers \
  npx playwright install chromium --only-shell
PLAYWRIGHT_BROWSERS_PATH=/tmp/opencode/markov-browsers npm run test:e2e
```

These are user-space browser binaries. CI installs its own browser dependencies.

## Persistent PostgreSQL profile

Install the optional driver and use an existing, privately administered database:

```bash
uv sync --all-extras
```

```dotenv
MARKOV_DATABASE_URL=postgresql+psycopg://markov:REPLACE_ME@db-host:5432/markov
MARKOV_APP_URL=https://markov.example.org
MARKOV_COOKIE_SECURE=true
MARKOV_ALLOWED_ORIGINS=["https://markov.example.org"]
MARKOV_DEMO_ENABLED=false
```

Put an HTTPS reverse proxy in front of `markov serve`. Run it under the host's
process supervisor. The `.env` database password is a server credential and never
belongs in the browser or model context.

For a separate worker process, set `MARKOV_EMBEDDED_WORKER=false` on the API and
run `uv run markov worker` with the same database configuration. Database claims
remain authoritative across workers. The local SQLite profile is intended for a
single API process; use PostgreSQL when increasing service concurrency.

## Backup and restore

SQLite artifacts and metadata are in the same database. A consistent online backup:

```bash
uv run markov backup --out /persistent/path/markov-backups
```

This uses SQLite's backup API and runs `PRAGMA integrity_check`; do not copy a live
database file as a substitute. Backup files contain private collaboration data and
credentials' hashes. POSIX backups and client profiles are created with mode `0600`.
Windows client files inherit the user's configuration-directory ACL.

To restore:

1. Stop the API, embedded/separate workers, and any operator processes writing the DB.
2. Preserve the current database as a separate backup.
3. Place a verified backup at a **new** database path and point `MARKOV_DATABASE_URL`
   to it. This makes rollback reversible.
4. Run `uv run markov migrate`, then `uv run markov serve`.
5. Check `/healthz`, sign in, inspect a checkpoint and its file hashes, and inspect
   any running attempts that now need reconciliation.

For PostgreSQL, use `pg_dump --format=custom` and `pg_restore` into a fresh database.
All artifact contents are included. Test restore before relying on a backup strategy.

## Lost runners and uncertain outcomes

An expired lease moves a task to `reconciling`. Check the original environment and
any side effects before closing the attempt. The UI lets an agent/exploration owner
record a confirmed failed or cancelled outcome with a note:

```bash
markov task reconcile TASK_ID --outcome failed \
  --note "Checked the local process and output; no usable result was produced."
```

Then create a new request if work should continue. Terminal tasks are not reopened.

The connector persists a result before uploading it. If the response is lost, retry
the stored upload while its lease is still valid:

```bash
markov runner retry-result ATTEMPT_ID --profile /path/to/runner.json
```

This retries the identical result, not its command. Expired/revoked attempts remain
fenced; preserve their local record for an owner's reconciliation.

## Upgrades

Back up, stop the old process, update the checkout, run `uv sync --frozen --all-extras`,
`npm --prefix web ci`, `npm --prefix web run build`, and `uv run markov migrate`.
Restart and inspect health and queued work. Schema downgrade is not a data rollback;
restore a prior backup into a new path/database when necessary.

The [research recovery runbook](runbooks/studio-recovery.md) covers v0.2 tables,
output journals, uncertain scheduler operations and data-preserving rollback.

## Troubleshooting

| Symptom | What to inspect |
| --- | --- |
| Blank/unbuilt web entry | Run `npm --prefix web run build` |
| Login works but no project | Create a project or accept a valid invitation |
| Request remains queued | Agent pause state, runner heartbeat, capability/recipe match, current memberships |
| Model error or empty answer | `markov doctor`; model endpoint; output token budget (includes provider reasoning tokens) |
| Old result cannot publish | Expected epoch, lease expiry, cancellation state, manifest hash |
| Checkpoint preview rejected | Relative paths, UTF-8 limits, secret warnings, current base checkpoint |
| Recipe rejected before running | Local recipe hash and selected local source hashes differ from the approval |
| Origin error | Browser origin must match `MARKOV_ALLOWED_ORIGINS`; use one-origin deployment or the Vite proxy |

Logs carry task/attempt/request IDs. Provider bodies, platform tokens, and raw
validation inputs are not intentionally logged. The observable event history can
be exported from each exploration; exporting does not execute tools again.
