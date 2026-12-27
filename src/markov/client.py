"""One authenticated client used by the CLI and stdio MCP adapter."""

import json
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from platformdirs import user_config_path


class ClientError(Exception):
    def __init__(self, message: str, status: int = 0, code: str = "CLIENT_ERROR") -> None:
        self.status = status
        self.code = code
        super().__init__(message)


def config_dir() -> Path:
    override = os.environ.get("MARKOV_CLIENT_CONFIG_DIR")
    return Path(override).expanduser() if override else user_config_path("markov", appauthor=False)


def read_private_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def write_private_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as file:
        temporary = Path(file.name)
        os.chmod(temporary, 0o600)
        json.dump(data, file, indent=2, ensure_ascii=False)
        file.write("\n")
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class MarkovClient:
    def __init__(
        self, url: str | None = None, token: str | None = None, *, source: str = "cli"
    ) -> None:
        load_dotenv(override=False)
        saved = read_private_json(config_dir() / "client.json")
        self.url = (
            url
            or os.environ.get("MARKOV_URL")
            or saved.get("url")
            or os.environ.get("MARKOV_APP_URL")
            or "http://localhost:8000"
        ).rstrip("/")
        self.token = token or os.environ.get("MARKOV_TOKEN") or saved.get("token") or ""
        if not self.url.startswith(("http://", "https://")):
            raise ClientError("MARKOV_URL must be an HTTP(S) server URL.")
        headers = {"X-Markov-Client": source}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        self.http = httpx.Client(
            base_url=self.url,
            timeout=30,
            trust_env=False,
            follow_redirects=False,
            headers=headers,
        )

    def call(
        self,
        method: str,
        path: str,
        data: Any = None,
        *,
        key: str | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> Any:
        request_headers = headers or {}
        if key:
            request_headers = {**request_headers, "Idempotency-Key": key}
        try:
            response = self.http.request(
                method,
                "/v1" + path,
                json=data,
                headers=request_headers,
                timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT,
            )
        except httpx.HTTPError as error:
            raise ClientError(
                f"Cannot reach Markov at {self.url}. Check the server or SSH tunnel."
            ) from error
        try:
            result = response.json()
        except ValueError as error:
            raise ClientError(
                f"Markov returned an invalid response (HTTP {response.status_code}).",
                response.status_code,
            ) from error
        if response.is_error:
            detail = result.get("error", {})
            raise ClientError(
                detail.get("message", f"Request failed ({response.status_code})"),
                response.status_code,
                detail.get("code", "REQUEST_FAILED"),
            )
        return result

    def get(self, path: str) -> Any:
        return self.call("GET", path)

    def post(
        self, path: str, data: Any = None, *, key: str | None = None, timeout: float | None = None
    ) -> Any:
        return self.call("POST", path, data or {}, key=key, timeout=timeout)

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> "MarkovClient":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def ask(
        self,
        workspace_id: str,
        agent: str,
        question: str,
        *,
        checkpoint_id: str | None = None,
        title: str | None = None,
        peer: str | None = None,
        gap_finder: str | None = None,
        roundtable: list[str] | None = None,
        key: str | None = None,
        acceptance_criteria: list[str] | None = None,
        research_publication_ids: list[str] | None = None,
        source_annotation_id: str | None = None,
        section_target: dict[str, Any] | None = None,
        parent_message_id: str | None = None,
        skill_ids: list[str] | None = None,
        runner_id: str | None = None,
        acp_profile: str | None = None,
    ) -> dict[str, Any]:
        workspace = self.get(f"/workspaces/{workspace_id}")
        target = next(
            (
                p
                for p in workspace["principals"]
                if p["kind"] == "agent" and (p["id"] == agent or p["handle"] == agent.lstrip("@"))
            ),
            None,
        )
        if not target:
            raise ClientError("This agent is not a participant in the exploration.")
        checkpoint = checkpoint_id or workspace["workspace"]["current_checkpoint_id"]
        if not checkpoint:
            raise ClientError("Publish a checkpoint before asking an agent to analyze it.")
        data: dict[str, Any] = {
            "title": title or question.splitlines()[0][:160],
            "body": question,
            "checkpoint_id": checkpoint,
            "target_kind": "agent",
            "target_id": target["id"],
            "kind": "analysis",
        }
        if acceptance_criteria:
            data["acceptance_criteria"] = acceptance_criteria
        if research_publication_ids:
            data["research_publication_ids"] = research_publication_ids
        if source_annotation_id:
            data["source_annotation_id"] = source_annotation_id
        if section_target:
            data["section_target"] = section_target
        if parent_message_id:
            data["parent_message_id"] = parent_message_id
        if runner_id:
            data["runner_id"] = runner_id
        if acp_profile:
            data["acp_profile"] = acp_profile
        if skill_ids:
            # Accept a skill's handle as well as its ID.
            handles: dict[str, str] = {}
            if any(not re.fullmatch(r"[a-f0-9]{32}", item) for item in skill_ids):
                handles = {
                    skill["handle"]: skill["id"]
                    for skill in self.get(
                        f"/projects/{workspace['workspace']['project_id']}/skills"
                    )
                }
            resolved = []
            for item in skill_ids:
                if re.fullmatch(r"[a-f0-9]{32}", item):
                    resolved.append(item)
                elif item.lstrip("@") in handles:
                    resolved.append(handles[item.lstrip("@")])
                else:
                    raise ClientError(f"{item} is not a skill in this project.")
            data["skill_ids"] = resolved

        def resolve_agent(name: str) -> dict[str, Any]:
            match = next(
                (
                    p
                    for p in workspace["principals"]
                    if p["kind"] == "agent" and (p["id"] == name or p["handle"] == name.lstrip("@"))
                ),
                None,
            )
            if not match:
                raise ClientError(f"{name} is not a participant in the exploration.")
            return match

        if peer:
            data["peer_agent_id"] = resolve_agent(peer)["id"]
        if gap_finder:
            data["gap_finder_agent_id"] = resolve_agent(gap_finder)["id"]
        if roundtable:
            data["roundtable_agent_ids"] = [resolve_agent(name)["id"] for name in roundtable]
        return self.post(f"/workspaces/{workspace_id}/requests", data, key=key or str(uuid.uuid4()))

    def dispute_objection(
        self,
        task_id: str,
        objection_id: str,
        note: str,
        *,
        key: str | None = None,
    ) -> dict[str, Any]:
        """Record a disagreement with a disposition, sending a fresh or retried Idempotency-Key."""
        return self.post(
            f"/tasks/{task_id}/objections/{objection_id}/disputes",
            {"note": note},
            key=key or str(uuid.uuid4()),
        )
