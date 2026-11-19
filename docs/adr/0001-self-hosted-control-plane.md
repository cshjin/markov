# A Python control plane with a zero-service local profile

The first deployment is a user-owned Perlmutter environment without sudo. We use
FastAPI, SQLAlchemy, Alembic, and a Python connector alongside a React/TypeScript
web application. This deliberately adjusts the baseline's all-TypeScript stack
to support `uv` installation, existing Python workflows, and a single-process start.

SQLite is the default small-team/local profile; PostgreSQL is selectable by URL.
Text artifact versions live transactionally with their metadata, behind the same
authorization checks. This gives consistent backups and avoids requiring S3,
Redis, Docker, or an external identity provider before the first collaboration.
Artifacts have explicit size limits; a future large-object store needs an independent migration.

SQLite writes are serialized with `BEGIN IMMEDIATE`; PostgreSQL uses row locks.
SQLite runs in WAL mode with `synchronous=NORMAL`. The rollback journal could not
sustain concurrent long-poll readers and a writer on a single-node install: every
reader holds a shared lock that blocks the writer, so a bounded HTTP read could
starve every write (and every inbox notification) for the full busy timeout. WAL
lets readers proceed alongside the single writer and is the supported mode for
single-process local installs. A durable local volume or PostgreSQL remains the
intended long-lived deployment choice; backups use the SQLite backup API rather
than file copy, so the journal mode is not part of the backup contract. Alembic
is the sole schema upgrade path.

The API uses opaque, revocable credentials and Argon2 password verification.
OIDC can be added later without changing participant identities. CLI/MCP use
separately revocable tokens; runner tokens are bound to a single agent and runner.
Browser sessions use HttpOnly cookies and origin/header checks on writes.
