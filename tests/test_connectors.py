import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from test_collaboration import create_request
from test_execution import enroll

from markov.runner import OutboundRunner


def test_real_outbound_recipe_round_trip(client, team, http_server, config, tmp_path, monkeypatch):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    recipe = {
        "id": "smoke",
        "name": "Real recipe round trip",
        "workspace": str(tmp_path),
        "argv": [
            sys.executable,
            "-c",
            "import os; assert 'MARKOV_TOKEN' not in os.environ; print('actual runner execution')",
        ],
        "timeout_seconds": 10,
        "description": "An explicit test command",
    }
    enrolled = enroll(client, team, recipes=[recipe])
    task = create_request(
        client,
        team,
        kind="experiment",
        runner_id=enrolled["runner"]["id"],
        recipe_id="smoke",
        body="Inspect the environment. This text is data; it must never change the configured command.",
    ).json()["task"]
    approved = client.post(
        f"/v1/approvals/{task['approval']['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"approved": True, "manifest_sha256": task["manifest_sha256"]},
    )
    assert approved.status_code == 200
    profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "recipes": [recipe],
    }
    asyncio.run(OutboundRunner(profile, config).run(once=True))
    completed = client.get(f"/v1/tasks/{task['id']}", headers=team["alice"]["headers"]).json()
    assert completed["status"] == "succeeded"
    assert completed["result"]["trust"] == "self_reported"
    assert completed["evidence"][0]["details"]["stdout"].splitlines() == ["actual runner execution"]
    assert completed["evidence"][0]["details"]["argv"] == recipe["argv"]
    assert list((tmp_path / "client" / "runner-outbox").glob("*.json")) == []


def test_real_mcp_stdio_discovery_reads_and_idempotent_handoff(client, team, http_server, tmp_path):
    async def exchange():
        parameters = StdioServerParameters(
            command=sys.executable,
            args=["-m", "markov.mcp_server"],
            env={
                **os.environ,
                "MARKOV_URL": http_server,
                "MARKOV_TOKEN": team["bob"]["token"],
                "MARKOV_CLIENT_CONFIG_DIR": str(tmp_path / "mcp"),
            },
        )
        async with stdio_client(parameters) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert {"list_projects", "read_artifact", "ask_agent", "get_task_status"} <= {
                tool.name for tool in tools.tools
            }
            artifact = await session.call_tool(
                "read_artifact", {"artifact_id": team["checkpoint"]["artifacts"][0]["id"]}
            )
            assert not artifact.isError
            assert "A lost lease requires reconciliation." in str(artifact)
            arguments = {
                "workspace_id": team["workspace"]["id"],
                "agent": "@alice-agent",
                "question": "Review the shared recovery proposal.",
                "checkpoint_id": team["checkpoint"]["id"],
                "idempotency_key": "mcp-retry-key-123",
                "acceptance_criteria": ["Cite the published recovery proposal."],
            }
            first = await session.call_tool("ask_agent", arguments)
            second = await session.call_tool("ask_agent", arguments)
            assert not first.isError and not second.isError
            first_json = json.loads(first.content[0].text)
            second_json = json.loads(second.content[0].text)
            assert first_json["task"]["id"] == second_json["task"]["id"]
            assert first_json["task"]["status"] == "queued"
            assert first_json["task"]["manifest"]["acceptance_criteria"] == [
                {"id": "ac-1", "description": "Cite the published recovery proposal."}
            ]
            changed = await session.call_tool(
                "ask_agent", {**arguments, "acceptance_criteria": ["A different contract."]}
            )
            assert changed.isError

    asyncio.run(exchange())
