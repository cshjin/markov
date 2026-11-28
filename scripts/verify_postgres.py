"""Run persistence contracts on a disposable local PostgreSQL, never a deployment DB.

Usage: uv run --with pgserver python scripts/verify_postgres.py [pytest arguments]
The optional package bundles PostgreSQL binaries; it is not an application dependency.
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import psycopg
from sqlalchemy.engine import make_url


def main() -> int:
    base = Path("/tmp/opencode") if Path("/tmp/opencode").is_dir() else None
    with tempfile.TemporaryDirectory(prefix="markov-postgres-", dir=base) as directory:
        root = Path(directory)
        runtime = root / "runtime"
        runtime.mkdir(mode=0o700)
        os.environ["XDG_RUNTIME_DIR"] = str(runtime)
        import pgserver

        server = pgserver.get_server(root / "postgres", cleanup_mode="stop")
        try:
            with psycopg.connect(server.get_uri(), autocommit=True) as db:
                print(db.execute("SELECT version()").fetchone()[0], flush=True)
                db.execute("CREATE DATABASE markov_test_studio")
            url = make_url(server.get_uri(database="markov_test_studio")).set(
                drivername="postgresql+psycopg"
            )
            env = {k: v for k, v in os.environ.items() if not k.startswith("MARKOV_")}
            env["PYTHON_DOTENV_DISABLED"] = "1"
            env["MARKOV_TEST_DATABASE_URL"] = url.render_as_string(hide_password=False)
            return subprocess.run(
                [sys.executable, "-m", "pytest", *sys.argv[1:]], env=env, check=False
            ).returncode
        finally:
            server.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
