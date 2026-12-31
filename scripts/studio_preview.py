"""Seed an isolated research preview, or verify its real local numerical slice.

No scheduler command or allocation is used, and the developer's .env does not
configure the preview. Hosted agents use the deterministic fixture unless
--model configured selects the MARKOV_MODEL_* service (from the environment, then
./.env). Existing preview data is retained. --verify-only defaults to a disposable
database.
"""

import argparse
import contextlib
import json
import os
import socket
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import uvicorn


def configured_model() -> dict[str, Any]:
    """MARKOV_MODEL_* settings from the environment, then ./.env; never the mock."""
    from dotenv import dotenv_values

    values = {**dotenv_values(".env"), **os.environ}
    model: dict[str, Any] = {
        key.removeprefix("MARKOV_").lower(): value
        for key, value in values.items()
        if key.startswith("MARKOV_MODEL_") and value
    }
    if "model_profiles" in model and isinstance(model["model_profiles"], str):
        try:
            parsed = json.loads(model["model_profiles"])
        except ValueError as error:
            raise SystemExit("MARKOV_MODEL_PROFILES must be a valid JSON object.") from error
        if not isinstance(parsed, dict):
            raise SystemExit("MARKOV_MODEL_PROFILES must be a JSON object.")
        model["model_profiles"] = parsed
    if model.setdefault("model_provider", "openai") != "openai":
        raise SystemExit(
            "--model configured resolved to the mock adapter. Set MARKOV_MODEL_PROVIDER=openai "
            "or omit --model to use the labeled fixture."
        )
    return model


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8012)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--report", type=Path)
    parser.add_argument(
        "--model",
        choices=["mock", "configured"],
        default="mock",
        help="Hosted agents: the deterministic fixture, or the MARKOV_MODEL_* service.",
    )
    args = parser.parse_args()
    with contextlib.ExitStack() as stack:
        if args.data_dir:
            root = args.data_dir.resolve()
        elif args.verify_only:
            base = "/tmp/opencode" if Path("/tmp/opencode").is_dir() else None
            root = Path(
                stack.enter_context(tempfile.TemporaryDirectory(prefix="markov-studio-", dir=base))
            )
        else:
            root = Path(".markov/studio-preview").resolve()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        model = (
            configured_model()
            if args.model == "configured"
            else {"model_provider": "mock", "model_profiles": {}}
        )
        os.environ["PYTHON_DOTENV_DISABLED"] = "1"
        os.environ["MARKOV_CLIENT_CONFIG_DIR"] = str(root / "client")

        from markov import __version__
        from markov.access import PortInUse, bind_listener
        from markov.cli import model_status, port_message, print_access
        from markov.client import MarkovClient, read_private_json, write_private_json
        from markov.config import Settings
        from markov.db import Database
        from markov.main import create_app
        from markov.migration import upgrade_database
        from markov.research_example import create_example, execute_local_example
        from markov.seed import seed_demo

        if args.verify_only:
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
        else:
            try:
                sock = bind_listener("127.0.0.1", args.port)
            except PortInUse as error:
                raise SystemExit(port_message("127.0.0.1", args.port)) from error
        port = sock.getsockname()[1]
        # The browser, the printed commands and device-login links all use localhost.
        url = f"http://localhost:{port}"
        settings = Settings(
            _env_file=None,
            database_url=f"sqlite:///{root / 'preview.sqlite3'}",
            data_dir=root,
            demo_enabled=True,
            embedded_worker=True,
            app_url=url,
            allowed_origins=[url, f"http://127.0.0.1:{port}"],
            **model,
        )
        endpoint_status = None if settings.model_provider == "mock" else model_status(settings)
        if endpoint_status and endpoint_status != "available":
            print(
                f"Warning: {settings.model_name} at the configured endpoint is {endpoint_status}; "
                "agent questions will fail visibly until it is available.",
                flush=True,
            )
        database = Database(settings.database_url)
        upgrade_database(database.engine)
        seed_demo(database, settings)
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(settings, database, migrate=False), log_level="warning", access_log=False
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            if not server.started:
                raise RuntimeError("The isolated preview server could not start.")
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}",
                headers={"X-Markov-Client": "web", "Origin": url},
                trust_env=False,
            ) as http:
                http.post("/v1/auth/demo", json={"persona": "john"}).raise_for_status()
                token = http.post("/v1/auth/tokens", json={"name": "Preview setup", "days": 1})
                token.raise_for_status()
                credential = token.json()["token"]
            with MarkovClient(url=f"http://127.0.0.1:{port}", token=credential) as client:
                report_path = root / "example.json"
                report = read_private_json(report_path)
                if not report:
                    project = client.get("/projects")[0]
                    example = create_example(client, project["id"])
                    report = execute_local_example(client, example, root, root / "runner.json")
                    write_private_json(report_path, report)
                # The same isolated database may restart on a different local port.
                # Update only transport location, preserving identity and authorization.
                endpoint_path = root / "runner.json"
                endpoint = read_private_json(endpoint_path)
                if endpoint and endpoint.get("url") != url:
                    write_private_json(endpoint_path, {**endpoint, "url": url})
                results = [
                    client.get(f"/research/publications/{identifier}")
                    for identifier in report["result_ids"]
                ]
                assert len(results) == 3
                assert all(result["content"]["validity_status"] == "valid" for result in results)
                assert all(result["content"]["origin"] == "owner_managed" for result in results)
                figures = [
                    client.get(f"/research/publications/{identifier}")
                    for identifier in report["figure_ids"]
                ]
                assert {figure["content"]["definition"]["chart"] for figure in figures} == {
                    "scatter",
                    "line",
                }
                assert all(
                    {row["result_id"] for row in figure["content"]["rows"]}
                    == set(report["result_ids"])
                    for figure in figures
                )
                export = client.get(f"/workspaces/{report['workspace_id']}/export")
                assert len(export["research"]["runs"]) == 3
                assert not export["research"]["facility_jobs"]
                report.update(
                    {
                        "url": f"{url}/explorations/{report['workspace_id']}?tab=research",
                        "verified_version": __version__,
                        "verified_at": time.time(),
                        "checks": {
                            "actual_local_runs": 3,
                            "valid_analytic_example_results": 3,
                            "figure_versions": 2,
                            "complete_research_export": True,
                            "facility_jobs": 0,
                        },
                        # The configured adapter and its endpoint at start; no model call
                        # is made or claimed by this verification.
                        "model_adapter": "deterministic_fixture"
                        if settings.model_provider == "mock"
                        else f"{settings.model_provider}:{settings.model_name}",
                        "model_endpoint_at_start": endpoint_status,
                        "human_acceptance": "pending",
                    }
                )
                client.post("/auth/logout")
            if args.report:
                write_private_json(args.report, report)
            print(json.dumps(report, indent=2, ensure_ascii=False), flush=True)
            if not args.verify_only:
                print_access(settings, "127.0.0.1", port)
                print(
                    f"Sign in through the John Doe or Jane Doe demo entrance. PID {os.getpid()}; preview data stays in {root}.",
                    flush=True,
                )
                thread.join()
        except KeyboardInterrupt:
            pass
        finally:
            server.should_exit = True
            thread.join(timeout=15)
            sock.close()
            database.close()


if __name__ == "__main__":
    main()
