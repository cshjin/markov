"""Isolated deterministic test server; never uses a developer's .env or database."""

import os
import tempfile
from pathlib import Path

import uvicorn

from markov.config import Settings
from markov.db import Database
from markov.main import create_app
from markov.migration import upgrade_database
from markov.seed import seed_demo


def _e2e_port() -> int:
    raw = os.environ.get("MARKOV_E2E_PORT", "").strip()
    if not raw:
        return 8765
    port = int(raw)
    if not 1 <= port <= 65535:
        raise ValueError(f"MARKOV_E2E_PORT must be between 1 and 65535 (got {raw!r})")
    return port


def main() -> None:
    tmpdir = os.environ.get("TMPDIR", "").strip()
    base = (
        Path(tmpdir)
        if tmpdir and Path(tmpdir).is_dir()
        else (Path("/tmp/opencode") if Path("/tmp/opencode").is_dir() else None)
    )
    port = _e2e_port()
    default_profiles = {
        "gemma": {
            "label": "Gemma 4 31B (ALCF)",
            "model_name": "google/gemma-4-31B-it",
            "max_tokens": 16384,
        },
        "qwen": {
            "label": "Qwen3 235B (ALCF)",
            "model_name": "Qwen/Qwen3-235B-A22B",
            "max_tokens": 12288,
        },
    }
    with tempfile.TemporaryDirectory(prefix="markov-e2e-", dir=base) as directory:
        settings = Settings(
            _env_file=None,
            database_url=f"sqlite:///{Path(directory) / 'e2e.db'}",
            data_dir=Path(directory),
            demo_enabled=True,
            model_provider="mock",
            **(
                {}
                if os.environ.get("MARKOV_MODEL_PROFILES", "").strip()
                else {"model_profiles": default_profiles}
            ),
            embedded_worker=True,
            worker_poll_seconds=0.2,
            app_url=f"http://127.0.0.1:{port}",
            allowed_origins=[f"http://127.0.0.1:{port}", f"http://localhost:{port}"],
        )
        database = Database(settings.database_url)
        upgrade_database(database.engine)
        seed_demo(database, settings)
        uvicorn.run(create_app(settings, database), host="127.0.0.1", port=port, access_log=False)
        database.close()


if __name__ == "__main__":
    main()
