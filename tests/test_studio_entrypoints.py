import asyncio
import base64
import json
import os
import sys

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from sqlalchemy import select
from typer.testing import CliRunner

from markov.cli import app
from markov.models import Event, EventSeq


def test_cli_runs_actual_bounded_example_and_preserves_private_bindings(
    client, team, http_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["alice"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "private"))
    profile = tmp_path / "endpoint.json"
    result = CliRunner().invoke(
        app,
        [
            "studio",
            "example",
            "--project",
            team["project"]["id"],
            "--execute-local",
            "--root",
            str(tmp_path),
            "--profile",
            str(profile),
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    # Runner emits progress before the final structured report.
    report = json.loads(result.output[result.output.index("{\n") :])
    assert report["facility_used"] is False and report["human_acceptance"] == "pending"
    assert len(report["result_ids"]) == 3 and len(report["figure_ids"]) == 2
    assert (
        str(tmp_path)
        not in client.get(
            f"/v1/workspaces/{report['workspace_id']}/pairings", headers=team["bob"]["headers"]
        ).text
    )
    if os.name != "nt":
        assert profile.stat().st_mode & 0o077 == 0
    assert "token" not in result.output


def test_event_cursor_recovers_late_insert_and_respects_current_audience(client, team, database):
    path = f"/v1/workspaces/{team['workspace']['id']}/events"
    headers = team["bob"]["headers"]
    first = client.get(path, headers=headers).json()
    assert first["events"] and first["next_cursor"]
    assert (
        client.get(path, headers=headers, params={"after": first["next_cursor"]}).json()["events"]
        == []
    )
    with database.session(write=True) as db:
        source = db.scalar(
            select(Event)
            .where(Event.workspace_id == team["workspace"]["id"])
            .order_by(Event.created_at)
        )
        # Every event takes the next sequence number; only its timestamp is late.
        counter = db.get(EventSeq, 1)
        counter.value += 1
        db.add(
            Event(
                seq=counter.value,
                tenant_id=source.tenant_id,
                project_id=source.project_id,
                workspace_id=source.workspace_id,
                created_at=source.created_at - 1,
                actor_kind="human",
                actor_id=team["alice"]["user"]["id"],
                on_behalf_of=team["alice"]["user"]["id"],
                kind="research.late_observation",
                summary="Late committed event",
                refs={},
            )
        )
    recovered = client.get(path, headers=headers, params={"after": first["next_cursor"]}).json()
    assert (
        recovered["reset_required"]
        and recovered["events"][0]["kind"] == "research.late_observation"
    )
    malformed = base64.urlsafe_b64encode(
        json.dumps({"workspace_id": team["workspace"]["id"], "id": [], "sequence": 1}).encode()
    ).decode()
    assert client.get(path, headers=headers, params={"after": malformed}).status_code == 422
    workspace = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
    ).json()["workspace"]
    client.patch(
        f"/v1/workspaces/{workspace['id']}",
        headers={**team["alice"]["headers"], "If-Match": str(workspace["version"])},
        json={"visibility": "restricted", "member_ids": []},
    )
    assert (
        client.get(path, headers=headers, params={"after": recovered["next_cursor"]}).status_code
        == 404
    )


def test_sse_uses_real_transport_and_revocation_ends_access(client, team, http_server):
    path = f"/v1/workspaces/{team['workspace']['id']}/events/stream"
    with (
        httpx.Client(base_url=http_server, headers=team["bob"]["headers"], timeout=10) as http,
        http.stream("GET", path) as response,
    ):
        assert (
            response.status_code == 200 and "text/event-stream" in response.headers["content-type"]
        )
        lines = response.iter_lines()
        assert next(lines) == "retry: 3000"
        next(lines)
        while next(lines) != "event: change":
            pass
        data = next(lines)
        assert json.loads(data.removeprefix("data: "))["events"]
        workspace = client.get(
            f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
        ).json()["workspace"]
        client.patch(
            f"/v1/workspaces/{workspace['id']}",
            headers={**team["alice"]["headers"], "If-Match": str(workspace["version"])},
            json={"visibility": "restricted", "member_ids": []},
        )
        assert "event: access_lost" in list(lines)


def test_mcp_studio_tools_do_not_expose_execution_approval(client, team, http_server, tmp_path):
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
            tools = {t.name for t in (await session.list_tools()).tools}
            assert {
                "list_research_publications",
                "propose_research_campaign",
                "annotate_research_figure",
            } <= tools
            assert not any(
                "approve" in name or "submit_job" in name or "confirm" in name for name in tools
            )
            published = await session.call_tool(
                "publish_research_definition",
                {
                    "workspace_id": team["workspace"]["id"],
                    "definition": {
                        "key": "mcp-problem",
                        "title": "MCP definition proposal",
                        "content": {
                            "type": "problem",
                            "definition": {"scale": 2},
                            "unit_system": "1",
                            "comparison_key": "mcp-study",
                        },
                    },
                },
            )
            assert not published.isError
            record = json.loads(published.content[0].text)
            assert record["confirmation"] is None
            read_back = await session.call_tool(
                "read_research_publication", {"publication_id": record["id"]}
            )
            assert not read_back.isError
            assert json.loads(read_back.content[0].text)["sha256"] == record["sha256"]

    asyncio.run(exchange())
