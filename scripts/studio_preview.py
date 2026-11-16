"""Seed an isolated research preview, or verify its real local numerical slice.

No developer .env, scheduler command or allocation is used. Hosted agents use the
deterministic fixture unless --model configured selects the MARKOV_MODEL_* service
from the environment. Existing preview data is retained. --verify-only defaults to
a disposable database.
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

import httpx
import uvicorn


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
        os.environ["PYTHON_DOTENV_DISABLED"] = "1"
        os.environ["MARKOV_CLIENT_CONFIG_DIR"] = str(root / "client")

        from markov import __version__
        from markov.access import free_port_near
        from markov.cli import print_access
        from markov.client import MarkovClient, read_private_json, write_private_json
        from markov.config import Settings
        from markov.db import Database
        from markov.main import create_app
        from markov.migration import upgrade_database
        from markov.research_example import create_example, execute_local_example
        from markov.seed import seed_demo

        sock = socket.socket()
        try:
            sock.bind(("127.0.0.1", 0 if args.verify_only else args.port))
        except OSError as error:
            sock.close()
            free = free_port_near("127.0.0.1", args.port) or args.port + 1
            raise SystemExit(
                f"Port {args.port} is already in use. Choose one with --port {free}."
            ) from error
        port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        settings = Settings(
            _env_file=None,
            database_url=f"sqlite:///{root / 'preview.sqlite3'}",
            data_dir=root,
            demo_enabled=True,
            embedded_worker=True,
            app_url=url,
            allowed_origins=[url, f"http://localhost:{port}"],
            **({"model_provider": "mock"} if args.model == "mock" else {}),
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
                base_url=url, headers={"X-Markov-Client": "web"}, trust_env=False
            ) as http:
                http.post("/v1/auth/demo", json={"persona": "jin"}).raise_for_status()
                token = http.post("/v1/auth/tokens", json={"name": "Preview setup", "days": 1})
                token.raise_for_status()
                credential = token.json()["token"]
            with MarkovClient(url=url, token=credential) as client:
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
                        "model_adapter": "deterministic_fixture"
                        if settings.model_provider == "mock"
                        else f"{settings.model_provider}:{settings.model_name}",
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
                    f"Sign in through the Jin or Maya demo entrance. PID {os.getpid()}; preview data stays in {root}.",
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
