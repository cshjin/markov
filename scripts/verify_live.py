"""Explicit live acceptance: CLI capture → MCP handoff → model → approved recipe.

This creates a separate verification project using the opt-in demo identities.
It never uploads the developer's repository or private conversation history.
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from markov.client import read_private_json, write_private_json


def call(client: httpx.Client, method: str, path: str, data: Any = None, **kwargs: Any) -> Any:
    response = client.request(method, "/v1" + path, json=data, **kwargs)
    response.raise_for_status()
    return response.json()


def cli(root: Path, url: str, token: str, *args: str) -> None:
    environment = {
        **os.environ,
        "MARKOV_URL": url,
        "MARKOV_TOKEN": token,
        "MARKOV_CLIENT_CONFIG_DIR": str(root / "client"),
    }
    result = subprocess.run(
        [sys.executable, "-m", "markov.cli", *args],
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode:
        raise RuntimeError(f"CLI {args[0]} failed:\n{result.stdout}\n{result.stderr}")


async def mcp_handoff(
    url: str,
    token: str,
    root: Path,
    workspace_id: str,
    checkpoint_id: str,
    agent_id: str,
    peer_id: str,
) -> str:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "markov.mcp_server"],
        env={
            **os.environ,
            "MARKOV_URL": url,
            "MARKOV_TOKEN": token,
            "MARKOV_CLIENT_CONFIG_DIR": str(root / "mcp"),
        },
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = await session.list_tools()
        assert "ask_agent" in {tool.name for tool in tools.tools}
        response = await session.call_tool(
            "ask_agent",
            {
                "workspace_id": workspace_id,
                "checkpoint_id": checkpoint_id,
                "agent": agent_id,
                "peer_agent": peer_id,
                "question": "请根据共享文件审查这个协作契约。先形成草案，再请另一个 Agent 检查，然后给出简洁的中文结论、来源和未验证项。明确区分审批、执行结果、独立复现；不要宣称已经运行测试。",
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        if response.isError:
            raise RuntimeError(str(response))
        content = response.content[0]
        assert content.type == "text"
        return json.loads(content.text)["task"]["id"]


def wait_result(client: httpx.Client, task_id: str, timeout: int = 660) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = call(client, "GET", f"/tasks/{task_id}")
        if task["status"] == "succeeded":
            return task
        if task["status"] not in {"queued", "running"}:
            raise RuntimeError(f"Live task ended as {task['status']}: {task.get('error')}")
        time.sleep(2)
    raise RuntimeError("Live model task exceeded the verification wait limit.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Explicitly allow creating a live verification project in the demo team.",
    )
    parser.add_argument("--out", type=Path, default=Path(".markov/verification"))
    args = parser.parse_args()
    if not args.demo:
        parser.error(
            "This live acceptance check requires --demo and an instance with demo mode enabled."
        )
    root = args.out.resolve() / datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    fixture = root / "workspace"
    fixture.mkdir(parents=True, mode=0o700)
    token_records = []
    with (
        httpx.Client(
            base_url=args.url,
            headers={"X-Markov-Client": "verification"},
            timeout=30,
            trust_env=False,
        ) as owner,
        httpx.Client(
            base_url=args.url,
            headers={"X-Markov-Client": "verification"},
            timeout=30,
            trust_env=False,
        ) as colleague,
    ):
        public = call(owner, "GET", "/config")
        if public["model_provider"] != "openai":
            raise RuntimeError(
                "Live acceptance requires the real OpenAI-compatible adapter, not mock."
            )
        call(owner, "POST", "/auth/demo", {"persona": "john"})
        call(colleague, "POST", "/auth/demo", {"persona": "jane"})
        # Cookies are human-session credentials; use the required browser header
        # for their explicit setup operations. CLI/MCP tokens are separate.
        owner.headers["X-Markov-Client"] = "web"
        colleague.headers["X-Markov-Client"] = "web"
        try:
            owner_me = call(owner, "GET", "/me")
            team = next(
                team for team in owner_me["teams"] if team["owner_id"] == owner_me["user"]["id"]
            )
            for client in [owner, colleague]:
                token_records.append(
                    (
                        client,
                        call(
                            client,
                            "POST",
                            "/auth/tokens",
                            {"name": "Live acceptance (temporary)", "days": 1},
                        ),
                    )
                )
            owner_token, colleague_token = [record["token"] for _, record in token_records]
            project = call(
                owner,
                "POST",
                "/projects",
                {
                    "tenant_id": team["id"],
                    "name": "Connector verification",
                    "description": "Real acceptance records from scripts/verify_live.py. Fictional inputs, actual transports and execution.",
                },
            )
            invitation = call(owner, "POST", f"/projects/{project['id']}/invitations", {})
            call(colleague, "POST", "/invitations/accept", {"token": invitation["token"]})
            workspace = call(
                owner,
                "POST",
                f"/projects/{project['id']}/workspaces",
                {
                    "title": "Live CLI → MCP → agent → runner acceptance",
                    "goal": "Verify a real collaboration handoff using only the selected synthetic contract and an actual named recipe.",
                },
            )
            agents = []
            for client, name, handle in [
                (owner, "Contract analyst", "contract-agent"),
                (colleague, "Evidence reviewer", "evidence-agent"),
            ]:
                agents.append(
                    call(
                        client,
                        "POST",
                        "/agents",
                        {
                            "project_id": project["id"],
                            "name": name,
                            "handle": handle,
                            "instructions": "Be concise, cite shared sources, and clearly distinguish analysis from actual execution.",
                        },
                    )
                )
            subprocess.run(["git", "init", "--quiet", str(fixture)], check=True)
            (fixture / "contract.md").write_text(
                "# Collaboration contract\n\nInitial local proposal.\n", encoding="utf-8"
            )
            subprocess.run(["git", "-C", str(fixture), "add", "contract.md"], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(fixture),
                    "-c",
                    "user.name=Markov verification",
                    "-c",
                    "user.email=verification@markov.invalid",
                    "commit",
                    "--quiet",
                    "-m",
                    "Local fixture baseline",
                ],
                check=True,
            )
            (fixture / "contract.md").write_text(
                "# Collaboration contract\n\nAn approval authorizes a particular action. A completed task is an execution outcome. Neither is proof of independent reproduction.\n\nThis is an uncommitted update to the local fixture.\n",
                encoding="utf-8",
            )
            (fixture / "check.py").write_text(
                "from pathlib import Path\ntext = Path('contract.md').read_text()\nassert 'approval authorizes' in text\nassert 'independent reproduction' in text\nprint('The actual named recipe checked the captured contract successfully.')\n",
                encoding="utf-8",
            )
            preview = root / "snapshot.json"
            cli(
                root,
                args.url,
                owner_token,
                "checkpoint",
                "preview",
                "--root",
                str(fixture),
                "--file",
                "contract.md",
                "--file",
                "check.py",
                "--title",
                "Unpushed, selected contract",
                "--summary",
                "Selected uncommitted and untracked files. No experiment has been run at this checkpoint.",
                "--out",
                str(preview),
            )
            cli(
                root,
                args.url,
                owner_token,
                "checkpoint",
                "publish",
                "--workspace",
                workspace["id"],
                "--preview",
                str(preview),
                "--yes",
            )
            first = call(owner, "GET", f"/workspaces/{workspace['id']}")["checkpoints"][0]
            assert first["manifest"]["base_commit"]
            assert len(first["artifacts"]) == 2
            print("1/4 CLI captured and published actual uncommitted/untracked files.", flush=True)
            task_id = asyncio.run(
                mcp_handoff(
                    args.url,
                    colleague_token,
                    root,
                    workspace["id"],
                    first["id"],
                    agents[0]["id"],
                    agents[1]["id"],
                )
            )
            analysis = wait_result(owner, task_id)
            evidence = analysis["evidence"][0]
            assert evidence["trust"] == "shared_context"
            assert evidence["details"]["provider"] == "openai"
            assert evidence["details"]["rounds"] == 3
            assert analysis["result"]["validation_status"] == "not_run"
            print(
                "2/4 MCP handoff completed three real model calls with attributed peer review.",
                flush=True,
            )
            recipe_agent = call(
                owner,
                "POST",
                "/agents",
                {
                    "project_id": project["id"],
                    "name": "Verification recipe runner",
                    "handle": "recipe-agent",
                    "execution_mode": "connector",
                },
            )
            recipe_file = root / "recipes.toml"
            recipe_file.write_text(
                f'[recipes.contract]\nname = "Check the captured contract"\nworkspace = {json.dumps(str(fixture))}\nargv = [{json.dumps(sys.executable)}, "check.py"]\ntimeout_seconds = 15\ndescription = "Actual, owner-approved local execution against selected source hashes."\n',
                encoding="utf-8",
            )
            profile = root / "runner.json"
            cli(
                root,
                args.url,
                owner_token,
                "runner",
                "enroll",
                "--agent",
                recipe_agent["id"],
                "--name",
                "Live verification runner",
                "--recipes",
                str(recipe_file),
                "--profile",
                str(profile),
            )
            runner_id = read_private_json(profile)["runner_id"]
            requested = call(
                colleague,
                "POST",
                f"/workspaces/{workspace['id']}/requests",
                {
                    "title": "Execute the captured contract check",
                    "body": "Run the named, registered contract check and return its actual evidence.",
                    "checkpoint_id": first["id"],
                    "target_kind": "agent",
                    "target_id": recipe_agent["id"],
                    "kind": "experiment",
                    "runner_id": runner_id,
                    "recipe_id": "contract",
                },
                headers={"Idempotency-Key": str(uuid.uuid4())},
            )["task"]
            assert requested["status"] == "approval_required"
            cli(
                root,
                args.url,
                owner_token,
                "task",
                "approve",
                requested["id"],
                "--yes",
                "--note",
                "Explicit approval for the verification fixture and selected source hashes.",
            )
            cli(root, args.url, owner_token, "runner", "start", "--profile", str(profile), "--once")
            executed = wait_result(owner, requested["id"])
            run_evidence = executed["evidence"][0]
            assert run_evidence["details"]["exit_code"] == 0
            assert run_evidence["trust"] == "self_reported"
            assert run_evidence["details"]["matched_inputs"] == ["check.py", "contract.md"]
            print(
                "3/4 Owner approval and a real outbound recipe execution returned matching-input evidence.",
                flush=True,
            )
            draft = call(
                owner,
                "POST",
                f"/workspaces/{workspace['id']}/checkpoint-drafts",
                {
                    "title": "Verified collaboration transport round trip",
                    "summary": "The CLI published selected unpublished files; MCP created a three-call real model collaboration; an owner-approved local recipe returned exit code 0. Analysis and self-reported execution remain distinct.",
                    "base_checkpoint_id": first["id"],
                    "source_task_id": analysis["id"],
                    "files": [
                        {"path": "analysis.md", "content": analysis["result"]["summary"]},
                        {"path": "execution.txt", "content": run_evidence["details"]["stdout"]},
                    ],
                },
            )["draft"]
            second = call(
                owner,
                "POST",
                f"/checkpoint-drafts/{draft['id']}/publish",
                {"manifest_sha256": draft["manifest_sha256"]},
            )
            state = call(owner, "GET", f"/workspaces/{workspace['id']}")
            for request in state["requests"]:
                if (
                    request["target_kind"] == "human"
                    and request["status"] == "pending"
                    and request["target_id"] == owner_me["user"]["id"]
                ):
                    call(
                        owner,
                        "POST",
                        f"/requests/{request['id']}/resolve",
                        {
                            "response": "Automated verification fixture: the transport contract is complete; no additional analysis is required.",
                            "continue_agent": False,
                        },
                    )
            call(owner, "POST", f"/runners/{runner_id}/revoke", {})
            for client, agent in [
                (owner, agents[0]),
                (colleague, agents[1]),
                (owner, recipe_agent),
            ]:
                call(client, "PATCH", f"/agents/{agent['id']}", {"paused": True})
            state = call(owner, "GET", f"/workspaces/{workspace['id']}")
            call(
                owner,
                "PATCH",
                f"/workspaces/{workspace['id']}",
                {"status": "archived"},
                headers={"If-Match": str(state["workspace"]["version"])},
            )
            for client in [owner, colleague]:
                for item in call(client, "GET", "/inbox"):
                    if item["workspace_id"] == workspace["id"]:
                        call(client, "POST", f"/inbox/{item['id']}/read", {})
            report = {
                "verified_at": datetime.now(UTC).isoformat(),
                "project_id": project["id"],
                "workspace_id": workspace["id"],
                "model": evidence["details"]["model"],
                "model_rounds": evidence["details"]["rounds"],
                "input_tokens": evidence["details"]["input_tokens"],
                "output_tokens": evidence["details"]["output_tokens"],
                "configured_cost_usd": evidence["details"]["cost_usd"],
                "model_task_id": analysis["id"],
                "model_trust": evidence["trust"],
                "recipe_task_id": executed["id"],
                "recipe_exit_code": run_evidence["details"]["exit_code"],
                "recipe_trust": run_evidence["trust"],
                "matched_local_inputs": run_evidence["details"]["matched_inputs"],
                "checkpoint_hashes": [first["manifest_sha256"], second["manifest_sha256"]],
            }
            write_private_json(root / "report.json", report)
            print(
                "4/4 Follow-up checkpoint published; verification runners paused/revoked.",
                flush=True,
            )
            print(json.dumps(report, indent=2))
            print(f"Private verification record: {root / 'report.json'}")
        finally:
            for client, record in token_records:
                call(client, "DELETE", f"/auth/tokens/{record['credential']['id']}")
            for client in [owner, colleague]:
                call(client, "POST", "/auth/logout", {})


if __name__ == "__main__":
    main()
