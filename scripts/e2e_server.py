"""Isolated deterministic test server; never uses a developer's .env or database."""

import os
import tempfile
from pathlib import Path
from typing import Any

import uvicorn

FIXTURE_PROFILES: dict[str, dict[str, Any]] = {
    "gemma": {
        "label": "Gemma 4 31B (Hosted)",
        "model_name": "google/gemma-4-31B-it",
        "provider": "mock",
        "max_tokens": 16384,
    },
    "qwen": {
        "label": "Qwen3 235B (Hosted)",
        "model_name": "Qwen/Qwen3-235B-A22B",
        "provider": "mock",
        "max_tokens": 12288,
    },
}


def isolate_e2e_env() -> None:
    """Clear operator model profile env and disable .env BEFORE importing markov.*."""
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    for key in [k for k in os.environ if k.casefold() == "markov_model_profiles"]:
        os.environ.pop(key, None)


def _e2e_port() -> int:
    raw = os.environ.get("MARKOV_E2E_PORT", "").strip()
    if not raw:
        return 8765
    port = int(raw)
    if not 1 <= port <= 65535:
        raise ValueError(f"MARKOV_E2E_PORT must be between 1 and 65535 (got {raw!r})")
    return port


def main() -> None:
    isolate_e2e_env()
    from markov.config import Settings
    from markov.db import Database
    from markov.main import create_app
    from markov.migration import upgrade_database
    from markov.seed import seed_demo

    tmpdir = os.environ.get("TMPDIR", "").strip()
    base = (
        Path(tmpdir)
        if tmpdir and Path(tmpdir).is_dir()
        else (Path("/tmp/opencode") if Path("/tmp/opencode").is_dir() else None)
    )
    port = _e2e_port()
    with tempfile.TemporaryDirectory(prefix="markov-e2e-", dir=base) as directory:
        settings = Settings(
            _env_file=None,
            database_url=f"sqlite:///{Path(directory) / 'e2e.db'}",
            data_dir=Path(directory),
            demo_enabled=True,
            model_provider="mock",
            model_profiles=FIXTURE_PROFILES,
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
