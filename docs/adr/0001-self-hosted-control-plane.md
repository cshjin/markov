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
SQLite's rollback journal avoids relying on WAL shared memory on the initial
parallel filesystem. A durable local volume or PostgreSQL is the intended
long-lived deployment choice. Alembic is the sole schema upgrade path.

The API uses opaque, revocable credentials and Argon2 password verification.
OIDC can be added later without changing participant identities. CLI/MCP use
separately revocable tokens; runner tokens are bound to a single agent and runner.
Browser sessions use HttpOnly cookies and origin/header checks on writes.
