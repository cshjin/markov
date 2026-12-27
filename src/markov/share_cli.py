"""`markov share`: explicitly preview and promote selected local explorations to a team hub.

This module opens the local SQLite database strictly read-only (`mode=ro`) and queries only
an explicit allowlist of shared exploration tables. It NEVER reads or transmits local
credentials, runner tokens, API tokens, passwords, session cookies, model API keys,
enrollments, private discussion bodies, or OpenCode private conversations.
"""

import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlencode

import typer
from platformdirs import user_data_path
from rich.console import Console
from rich.markup import escape
from rich.table import Table
from sqlalchemy.engine import make_url

from markov.client import (
    ClientError,
    MarkovClient,
    config_dir,
    read_private_json,
    write_private_json,
)
from markov.config import get_settings
from markov.security import canonical_hash, sha256
from markov.snapshots import redact_diagnostic_text

app = typer.Typer(
    no_args_is_help=True,
    help="Preview and promote selected local explorations to a team hub with provenance.",
)
console = Console(highlight=False)

_HEX32 = re.compile(r"^[a-f0-9]{32}$")
_SEQ_REF = re.compile(r"^c?([1-9][0-9]*)$", re.IGNORECASE)
_RESUME_STATE_FILE = "share-resume.json"


def _emit_json(data: Any) -> None:
    typer.echo(json.dumps(data, indent=2, ensure_ascii=False))


def _resolve_local_db(local_db: Path | None) -> Path:
    """Locate the local SQLite database (explicit path, env, sidecar, or local .markov DB)."""
    candidates: list[Path] = []
    if local_db is not None:
        resolved = local_db.expanduser().resolve()
        if not resolved.is_file():
            raise ClientError(f"Local Markov database not found: {resolved}")
        return resolved

    env_db = os.environ.get("MARKOV_LOCAL_DB")
    if env_db:
        candidates.append(Path(env_db).expanduser())

    candidates.extend(
        [
            Path(".markov/markov.db"),
            config_dir() / "personal" / "personal.sqlite3",
            user_data_path("markov", appauthor=False) / "personal" / "personal.sqlite3",
            user_data_path("markov", appauthor=False) / "personal.sqlite3",
        ]
    )
    try:
        parsed = make_url(get_settings().database_url)
        if parsed.get_backend_name() == "sqlite" and parsed.database:
            candidates.append(Path(parsed.database))
    except Exception:
        pass

    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved.is_file():
            return resolved
    raise ClientError(
        "No local Markov SQLite database found. Pass --local-db PATH to select one explicitly."
    )


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _source_instance_id(db_path: Path, tenant_id: str, override: str | None = None) -> str:
    if override:
        cleaned = override.strip()
        if not cleaned:
            raise ClientError("--source-instance-id cannot be empty.")
        return cleaned
    identity_file = db_path.parent / "identity.json"
    if identity_file.is_file() and not identity_file.is_symlink():
        try:
            data = json.loads(identity_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("tenant_id"), str):
                return f"personal:{data['tenant_id']}"
        except (OSError, ValueError):
            pass
    return f"local:{tenant_id}"


def _parse_json_column(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return default
    return default


def _select_local_workspace(conn: sqlite3.Connection, workspace_id: str | None) -> sqlite3.Row:
    if workspace_id:
        row = conn.execute(
            "SELECT id, tenant_id, project_id, title, goal, status, visibility, tags "
            "FROM workspaces WHERE id = ?",
            (workspace_id,),
        ).fetchone()
        if not row:
            raise ClientError(f"Local exploration '{workspace_id}' was not found in this database.")
        return row
    rows = conn.execute(
        "SELECT id, tenant_id, project_id, title, goal, status, visibility, tags "
        "FROM workspaces ORDER BY updated_at DESC"
    ).fetchall()
    if not rows:
        raise ClientError("This local database has no explorations to share.")
    if len(rows) > 1:
        listed = ", ".join(f"{r['id']} ({r['title']})" for r in rows[:5])
        raise ClientError(
            f"Multiple local explorations exist ({listed}). Select one with --workspace ID."
        )
    return rows[0]


def _select_checkpoints(
    all_rows: list[sqlite3.Row],
    checkpoint_refs: list[str] | None,
    all_checkpoints: bool,
) -> list[sqlite3.Row]:
    if not all_rows:
        raise ClientError("This local exploration has no published checkpoints yet.")
    if all_checkpoints and checkpoint_refs:
        raise ClientError("Use either --checkpoint or --all-checkpoints, not both.")
    if not all_checkpoints and not checkpoint_refs:
        available = ", ".join(f"c{r['sequence']} ({r['id'][:8]})" for r in all_rows[:8])
        raise ClientError(
            "Select checkpoints explicitly with --checkpoint ID (repeatable) or --all-checkpoints. "
            f"Available: {available}."
        )
    if all_checkpoints:
        return list(all_rows)

    by_id = {str(row["id"]): row for row in all_rows}
    by_seq = {int(row["sequence"]): row for row in all_rows}
    selected_ids: set[str] = set()
    for ref in checkpoint_refs or []:
        cleaned = ref.strip()
        if cleaned in by_id:
            selected_ids.add(cleaned)
            continue
        seq_match = _SEQ_REF.fullmatch(cleaned)
        if seq_match and int(seq_match.group(1)) in by_seq:
            selected_ids.add(str(by_seq[int(seq_match.group(1))]["id"]))
            continue
        raise ClientError(f"Local checkpoint '{ref}' was not found in this exploration.")
    return [row for row in all_rows if str(row["id"]) in selected_ids]


def _parse_map_agent_flags(flags: list[str] | None) -> dict[str, str]:
    mappings: dict[str, str] = {}
    for raw in flags or []:
        if "=" not in raw:
            raise ClientError(
                f"Invalid --map-agent '{raw}'. Expected LOCAL_HANDLE=HUB_HANDLE_OR_ID."
            )
        left, right = raw.split("=", 1)
        local_handle = left.strip().lstrip("@")
        hub_target = right.strip()
        if not local_handle or not hub_target:
            raise ClientError(
                f"Invalid --map-agent '{raw}'. Expected LOCAL_HANDLE=HUB_HANDLE_OR_ID."
            )
        if local_handle in mappings:
            raise ClientError(f"Duplicate --map-agent for local agent @{local_handle}.")
        mappings[local_handle] = hub_target
    return mappings


def build_promotion_bundle(
    db_path: Path,
    *,
    workspace_id: str | None,
    checkpoint_refs: list[str] | None,
    all_checkpoints: bool,
    include_decisions: bool,
    include_evidence: bool,
    agent_map_flags: list[str] | None,
    hub_agents: list[dict[str, Any]],
    title: str | None = None,
    goal: str | None = None,
    private: bool = False,
    source_instance_id_override: str | None = None,
) -> dict[str, Any]:
    """Read ONLY allowlisted tables from a local SQLite DB and assemble a promotion bundle."""
    explicit_agent_map = _parse_map_agent_flags(agent_map_flags)
    conn = _open_readonly(db_path)
    try:
        ws = _select_local_workspace(conn, workspace_id)
        ws_id = str(ws["id"])
        src_instance = _source_instance_id(
            db_path, str(ws["tenant_id"]), source_instance_id_override
        )

        all_cp_rows = conn.execute(
            "SELECT id, sequence, title, summary, manifest, manifest_sha256, created_at "
            "FROM checkpoints WHERE workspace_id = ? ORDER BY sequence ASC",
            (ws_id,),
        ).fetchall()
        selected_cp_rows = _select_checkpoints(all_cp_rows, checkpoint_refs, all_checkpoints)
        selected_cp_ids = {str(r["id"]) for r in selected_cp_rows}
        unselected_count = len(all_cp_rows) - len(selected_cp_rows)

        # Build checkpoint items with verified local artifact content hashes.
        checkpoints_payload: list[dict[str, Any]] = []
        for cp in selected_cp_rows:
            cp_id = str(cp["id"])
            manifest = _parse_json_column(cp["manifest"], {})
            artifact_rows = conn.execute(
                "SELECT path, kind, content, sha256, mode "
                "FROM artifact_versions WHERE checkpoint_id = ? ORDER BY path ASC",
                (cp_id,),
            ).fetchall()
            files_payload: list[dict[str, Any]] = []
            for art in artifact_rows:
                content = str(art["content"])
                actual_sha = sha256(content.encode("utf-8"))
                stored_sha = str(art["sha256"])
                if actual_sha != stored_sha:
                    raise ClientError(
                        f"Local artifact integrity check failed for {art['path']} in c{cp['sequence']}."
                    )
                files_payload.append(
                    {
                        "path": str(art["path"]),
                        "content": content,
                        "mode": str(art["mode"]),
                        "kind": str(art["kind"]),
                        "sha256": stored_sha,
                    }
                )
            checkpoints_payload.append(
                {
                    "source_checkpoint_id": cp_id,
                    "source_sequence": int(cp["sequence"]),
                    "title": str(cp["title"]),
                    "summary": str(cp["summary"]),
                    "files": files_payload,
                    "deleted_paths": list(manifest.get("deleted_paths") or []),
                    "repository": str(manifest.get("repository") or ""),
                    "base_commit": str(manifest.get("base_commit") or ""),
                    "coverage": str(manifest.get("coverage") or "selected_files"),
                    "findings": list(manifest.get("findings") or []),
                    "risks": list(manifest.get("risks") or []),
                    "source_base_checkpoint_id": manifest.get("base_checkpoint_id"),
                    "source_task_id": manifest.get("source_task_id"),
                    "source_sha256": str(cp["manifest_sha256"]),
                }
            )

        # Decisions (strictly opt-in via --include-decisions, scoped to selected checkpoints).
        decisions_payload: list[dict[str, Any]] = []
        total_decisions = int(
            conn.execute(
                "SELECT COUNT(*) FROM decisions WHERE workspace_id = ?", (ws_id,)
            ).fetchone()[0]
        )
        if include_decisions:
            dec_rows = conn.execute(
                "SELECT id, checkpoint_id, title, rationale, accepts_checkpoint, created_at "
                "FROM decisions WHERE workspace_id = ? ORDER BY created_at ASC, id ASC",
                (ws_id,),
            ).fetchall()
            for dec in dec_rows:
                if str(dec["checkpoint_id"]) not in selected_cp_ids:
                    continue
                decisions_payload.append(
                    {
                        "source_decision_id": str(dec["id"]),
                        "source_checkpoint_id": str(dec["checkpoint_id"]),
                        "title": str(dec["title"]),
                        "rationale": str(dec["rationale"]),
                        "source_accepted_checkpoint": bool(dec["accepts_checkpoint"]),
                        "source_created_at": float(dec["created_at"]),
                    }
                )

        # Evidence summaries (strictly opt-in via --include-evidence, never failure diagnostics).
        evidence_payload: list[dict[str, Any]] = []
        referenced_agent_ids: set[str] = set()
        total_evidence = int(
            conn.execute(
                "SELECT COUNT(*) FROM evidence "
                "WHERE workspace_id = ? AND kind != 'failure_diagnostic'",
                (ws_id,),
            ).fetchone()[0]
        )
        local_agents_by_id: dict[str, dict[str, Any]] = {}
        local_agents_by_handle: dict[str, dict[str, Any]] = {}
        # Read ONLY safe public card metadata from local agents (never private instructions).
        for row in conn.execute(
            "SELECT id, handle, name, description, execution_mode, tagline, capabilities "
            "FROM agents WHERE project_id = ? ORDER BY created_at ASC",
            (str(ws["project_id"]),),
        ).fetchall():
            agent_id_str = str(row["id"])
            agent_handle_str = str(row["handle"])
            agent_info: dict[str, Any] = {
                "id": agent_id_str,
                "handle": agent_handle_str,
                "name": str(row["name"]),
                "description": str(row["description"] or ""),
                "execution_mode": str(row["execution_mode"] or "hosted"),
                "tagline": str(row["tagline"] or ""),
                "capabilities": list(_parse_json_column(row["capabilities"], [])),
            }
            local_agents_by_id[agent_id_str] = agent_info
            local_agents_by_handle[agent_handle_str] = agent_info

        if include_evidence:
            ev_rows = conn.execute(
                "SELECT id, checkpoint_id, task_id, kind, trust, details, sha256, created_at "
                "FROM evidence WHERE workspace_id = ? AND kind != 'failure_diagnostic' "
                "ORDER BY created_at ASC, id ASC",
                (ws_id,),
            ).fetchall()
            task_meta: dict[str, tuple[str, str | None, str]] = {}
            task_ids = sorted(
                {
                    str(r["task_id"])
                    for r in ev_rows
                    if r["task_id"] and str(r["checkpoint_id"]) in selected_cp_ids
                }
            )
            if task_ids:
                placeholders = ",".join("?" for _ in task_ids)
                for trow in conn.execute(
                    f"SELECT id, title, agent_id, result FROM tasks WHERE id IN ({placeholders})",
                    task_ids,
                ).fetchall():
                    res = _parse_json_column(trow["result"], {})
                    summary_text = (
                        redact_diagnostic_text(str(res.get("summary") or ""))[:4000]
                        if isinstance(res, dict)
                        else ""
                    )
                    task_meta[str(trow["id"])] = (
                        str(trow["title"]),
                        str(trow["agent_id"]) if trow["agent_id"] else None,
                        summary_text,
                    )
            for ev in ev_rows:
                if str(ev["checkpoint_id"]) not in selected_cp_ids:
                    continue
                details = _parse_json_column(ev["details"], {})
                if not isinstance(details, dict):
                    details = {}
                stored_sha = str(ev["sha256"])
                if canonical_hash(details) != stored_sha:
                    raise ClientError(
                        f"Local evidence integrity check failed for evidence '{ev['id']}'."
                    )
                task_id = str(ev["task_id"]) if ev["task_id"] else None
                ev_title, agent_id, ev_summary = (
                    task_meta[task_id] if task_id and task_id in task_meta else (None, None, "")
                )
                source_agent_handle: str | None = None
                if agent_id and agent_id in local_agents_by_id:
                    referenced_agent_ids.add(agent_id)
                    source_agent_handle = local_agents_by_id[agent_id]["handle"]
                trust_val = str(ev["trust"])
                if trust_val not in {"self_reported", "shared_context", "synthetic"}:
                    trust_val = "self_reported"
                evidence_payload.append(
                    {
                        "source_evidence_id": str(ev["id"]),
                        "source_checkpoint_id": str(ev["checkpoint_id"]),
                        "kind": str(ev["kind"]),
                        "trust": trust_val,
                        "title": ev_title,
                        "summary": ev_summary,
                        "source_agent_handle": source_agent_handle,
                        "details": details,
                        "source_sha256": stored_sha,
                    }
                )

        # Count messages WITHOUT reading a single message body.
        local_message_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM messages WHERE workspace_id = ?", (ws_id,)
            ).fetchone()[0]
        )

        # Build explicit agent mappings for --map-agent flags + evidence-referenced agents.
        hub_by_handle = {str(a["handle"]): a for a in hub_agents}
        agent_handles_to_map: list[str] = list(explicit_agent_map.keys())
        for aid in sorted(referenced_agent_ids):
            handle = local_agents_by_id[aid]["handle"]
            if handle not in explicit_agent_map:
                agent_handles_to_map.append(handle)

        agent_mappings_payload: list[dict[str, Any]] = []
        for local_handle in agent_handles_to_map:
            if local_handle not in local_agents_by_handle:
                raise ClientError(
                    f"Local agent @{local_handle} was not found in the local database."
                )
            info = local_agents_by_handle[local_handle]
            hub_target = explicit_agent_map.get(local_handle)
            target_agent_id: str | None = None
            target_handle: str | None = None
            create_if_missing = True
            if hub_target is not None:
                if _HEX32.fullmatch(hub_target):
                    target_agent_id = hub_target
                    create_if_missing = False
                elif hub_target.startswith("new:"):
                    target_handle = hub_target[4:].lstrip("@")
                    create_if_missing = True
                else:
                    clean_handle = hub_target.lstrip("@")
                    if clean_handle in hub_by_handle:
                        target_agent_id = str(hub_by_handle[clean_handle]["id"])
                        create_if_missing = False
                    else:
                        target_handle = clean_handle
                        create_if_missing = True
            agent_mappings_payload.append(
                {
                    "source_agent_id": info["id"],
                    "source_handle": info["handle"],
                    "source_name": info["name"],
                    "source_execution_mode": info["execution_mode"],
                    "source_description": info["description"],
                    "source_tagline": info["tagline"],
                    "source_capabilities": info["capabilities"],
                    "target_agent_id": target_agent_id,
                    "target_handle": target_handle,
                    "create_if_missing": create_if_missing,
                }
            )

        excluded_items = [
            "Local credentials, personal API tokens, passwords, and session cookies",
            "Local runner tokens, runner profiles, and enrollment tokens",
            "Private conversations, OpenCode sessions, and local discussion messages",
        ]
        if unselected_count:
            excluded_items.append(f"{unselected_count} unselected local checkpoint(s)")
        excluded_decisions = total_decisions - len(decisions_payload)
        if excluded_decisions > 0:
            excluded_items.append(f"{excluded_decisions} local decision(s)")
        excluded_evidence = total_evidence - len(evidence_payload)
        if excluded_evidence > 0:
            excluded_items.append(f"{excluded_evidence} local evidence record(s)")
        if local_message_count > 0:
            excluded_items.append(f"{local_message_count} local discussion message(s)")

        tags = list(_parse_json_column(ws["tags"], []))[:6]
        return {
            "source_instance_id": src_instance,
            "source_workspace_id": ws_id,
            "title": (title or str(ws["title"]))[:180],
            "goal": (goal or str(ws["goal"]))[:16000],
            "visibility": "restricted" if private else "project",
            "member_ids": [],
            "tags": tags,
            "checkpoints": checkpoints_payload,
            "decisions": decisions_payload,
            "evidence": evidence_payload,
            "agent_mappings": agent_mappings_payload,
            "excluded_summary": {
                "unselected_checkpoints": unselected_count,
                "private_sessions_excluded": True,
                "credentials_excluded": True,
                "excluded_items": excluded_items,
            },
        }
    finally:
        conn.close()


def _resume_state_path() -> Path:
    return config_dir() / _RESUME_STATE_FILE


def _resume_key_id(hub_url: str, project_id: str, bundle: dict[str, Any]) -> str:
    return f"{hub_url}|{project_id}|{bundle['source_instance_id']}|{bundle['source_workspace_id']}"


def _load_or_save_resume_key(
    hub_url: str,
    project_id: str,
    bundle: dict[str, Any],
    preview_sha256: str,
    explicit_key: str | None,
) -> tuple[str, bool]:
    if explicit_key:
        return explicit_key, False
    path = _resume_state_path()
    state = read_private_json(path)
    state_id = _resume_key_id(hub_url, project_id, bundle)
    saved = state.get(state_id)
    if (
        isinstance(saved, dict)
        and saved.get("preview_sha256") == preview_sha256
        and isinstance(saved.get("idempotency_key"), str)
    ):
        return saved["idempotency_key"], True
    key = f"promo-{uuid.uuid4().hex}"
    state[state_id] = {
        "idempotency_key": key,
        "preview_sha256": preview_sha256,
        "saved_at": time.time(),
    }
    write_private_json(path, state)
    return key, False


def _clear_resume_key(hub_url: str, project_id: str, bundle: dict[str, Any]) -> None:
    path = _resume_state_path()
    if not path.exists():
        return
    state = read_private_json(path)
    state_id = _resume_key_id(hub_url, project_id, bundle)
    if state_id in state:
        state.pop(state_id, None)
        write_private_json(path, state)


def _render_preview(data: dict[str, Any]) -> None:
    target = data["target_exploration"]
    action_label = (
        f"Append to existing hub exploration {target['workspace_id']}"
        if target["action"] == "append"
        else f"Create new hub exploration: {target['title']}"
    )
    console.print(f"\n[bold]Promotion preview[/bold] · {escape(action_label)}", markup=True)
    console.print(f"Preview SHA-256: [bold]{data['preview_sha256']}[/bold]")

    inc = data["included"]
    included_table = Table(title="Included in this promotion")
    for col in ("Kind", "Local ref", "Title / detail", "SHA-256"):
        included_table.add_column(col)
    for cp in inc["checkpoints"]:
        included_table.add_row(
            "checkpoint",
            f"local c{cp['source_sequence']} ({cp['source_checkpoint_id'][:8]})",
            f"{cp['title']} ({cp['file_count']} file(s), {cp['total_bytes']} B)",
            cp["source_sha256"][:16],
        )
    for dec in inc["decisions"]:
        included_table.add_row(
            "decision",
            dec["source_decision_id"][:8],
            f"{dec['title']} (hub team acceptance: no)",
            "—",
        )
    for ev in inc["evidence"]:
        included_table.add_row(
            f"evidence ({ev['trust']})",
            ev["source_evidence_id"][:8],
            str(ev.get("title") or ev["kind"]),
            ev["source_sha256"][:16],
        )
    if included_table.row_count:
        console.print(included_table)
    else:
        console.print("[dim]No new checkpoints, decisions, or evidence to promote.[/dim]")

    already = data["already_promoted"]
    if already["checkpoints"] or already["decisions"] or already["evidence"]:
        dup_table = Table(title="Already promoted (will be skipped)")
        for col in ("Kind", "Local ref", "Hub ref", "Title"):
            dup_table.add_column(col)
        for cp in already["checkpoints"]:
            dup_table.add_row(
                "checkpoint",
                f"local c{cp['source_sequence']}",
                f"hub c{cp['hub_sequence']} ({cp['hub_checkpoint_id'][:8]})",
                cp["title"],
            )
        for dec in already["decisions"]:
            dup_table.add_row(
                "decision", dec["source_decision_id"][:8], dec["hub_decision_id"][:8], dec["title"]
            )
        for ev in already["evidence"]:
            dup_table.add_row(
                "evidence", ev["source_evidence_id"][:8], ev["hub_evidence_id"][:8], ev["kind"]
            )
        console.print(dup_table)

    if data["agent_plan"]:
        agent_table = Table(title="Agent identity plan")
        for col in ("Local handle", "Action", "Hub handle", "Mode / policy"):
            agent_table.add_column(col)
        for item in data["agent_plan"]:
            agent_table.add_row(
                f"@{item['source_handle']}",
                item["action"],
                f"@{item['hub_handle']}",
                f"{item['execution_mode']} / {item['policy']}",
            )
        console.print(agent_table)

    excluded = data["excluded"]
    excl_table = Table(title="Excluded (never transmitted)")
    excl_table.add_column("Category")
    for item in excluded.get("excluded_items") or []:
        excl_table.add_row(item)
    console.print(excl_table)

    for warning in data.get("warnings") or []:
        console.print(f"Warning: {warning}", style="yellow", markup=False)
    console.print(f"[dim]{data['trust_notice']}[/dim]\n")


@app.command("preview")
def share_preview(
    project: Annotated[str, typer.Option("--project", "-p", help="Target hub project ID.")],
    local_db: Annotated[
        Path | None, typer.Option("--local-db", help="Path to local Markov SQLite database.")
    ] = None,
    workspace: Annotated[
        str | None,
        typer.Option(
            "--workspace", "-w", help="Local exploration ID (optional if only one exists)."
        ),
    ] = None,
    checkpoint: Annotated[
        list[str] | None,
        typer.Option(
            "--checkpoint",
            "-c",
            help="Explicit local checkpoint ID or sequence (e.g. c1); repeatable.",
        ),
    ] = None,
    all_checkpoints: Annotated[
        bool,
        typer.Option(
            "--all-checkpoints", help="Select all published checkpoints in the exploration."
        ),
    ] = False,
    include_decisions: Annotated[
        bool,
        typer.Option(
            "--include-decisions", help="Include local decisions on selected checkpoints."
        ),
    ] = False,
    include_evidence: Annotated[
        bool,
        typer.Option(
            "--include-evidence", help="Include local evidence summaries (trust preserved)."
        ),
    ] = False,
    map_agent: Annotated[
        list[str] | None,
        typer.Option(
            "--map-agent",
            help="Map a local agent to a hub agent (LOCAL=HUB_HANDLE_OR_ID or LOCAL=new:HANDLE).",
        ),
    ] = None,
    title: Annotated[
        str | None, typer.Option("--title", help="Override hub exploration title.")
    ] = None,
    goal: Annotated[
        str | None, typer.Option("--goal", help="Override hub exploration goal.")
    ] = None,
    private: Annotated[
        bool, typer.Option("--private", help="Create the hub exploration with restricted audience.")
    ] = False,
    source_instance_id: Annotated[
        str | None,
        typer.Option("--source-instance-id", help="Explicit local source instance identifier."),
    ] = None,
    hub_url: Annotated[
        str | None, typer.Option("--hub-url", help="Target team hub URL (defaults to MARKOV_URL).")
    ] = None,
    hub_token: Annotated[
        str | None,
        typer.Option("--hub-token", envvar="MARKOV_TOKEN", help="Hub personal API token."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON instead of tables.")] = False,
) -> None:
    """Inspect exactly what will be promoted and excluded. Writes nothing to the hub."""
    db_path = _resolve_local_db(local_db)
    with MarkovClient(url=hub_url, token=hub_token) as client:
        project_state = client.get(f"/projects/{quote(project, safe='')}")
        bundle = build_promotion_bundle(
            db_path,
            workspace_id=workspace,
            checkpoint_refs=checkpoint,
            all_checkpoints=all_checkpoints,
            include_decisions=include_decisions,
            include_evidence=include_evidence,
            agent_map_flags=map_agent,
            hub_agents=project_state.get("agents", []),
            title=title,
            goal=goal,
            private=private,
            source_instance_id_override=source_instance_id,
        )
        result = client.post(f"/projects/{quote(project, safe='')}/promotions/preview", bundle)
        if as_json:
            _emit_json(result)
        else:
            _render_preview(result)


@app.command("promote")
def share_promote(
    project: Annotated[str, typer.Option("--project", "-p", help="Target hub project ID.")],
    local_db: Annotated[
        Path | None, typer.Option("--local-db", help="Path to local Markov SQLite database.")
    ] = None,
    workspace: Annotated[
        str | None,
        typer.Option(
            "--workspace", "-w", help="Local exploration ID (optional if only one exists)."
        ),
    ] = None,
    checkpoint: Annotated[
        list[str] | None,
        typer.Option(
            "--checkpoint",
            "-c",
            help="Explicit local checkpoint ID or sequence (e.g. c1); repeatable.",
        ),
    ] = None,
    all_checkpoints: Annotated[
        bool,
        typer.Option(
            "--all-checkpoints", help="Select all published checkpoints in the exploration."
        ),
    ] = False,
    include_decisions: Annotated[
        bool,
        typer.Option(
            "--include-decisions", help="Include local decisions on selected checkpoints."
        ),
    ] = False,
    include_evidence: Annotated[
        bool,
        typer.Option(
            "--include-evidence", help="Include local evidence summaries (trust preserved)."
        ),
    ] = False,
    map_agent: Annotated[
        list[str] | None,
        typer.Option(
            "--map-agent",
            help="Map a local agent to a hub agent (LOCAL=HUB_HANDLE_OR_ID or LOCAL=new:HANDLE).",
        ),
    ] = None,
    title: Annotated[
        str | None, typer.Option("--title", help="Override hub exploration title.")
    ] = None,
    goal: Annotated[
        str | None, typer.Option("--goal", help="Override hub exploration goal.")
    ] = None,
    private: Annotated[
        bool, typer.Option("--private", help="Create the hub exploration with restricted audience.")
    ] = False,
    source_instance_id: Annotated[
        str | None,
        typer.Option("--source-instance-id", help="Explicit local source instance identifier."),
    ] = None,
    hub_url: Annotated[
        str | None, typer.Option("--hub-url", help="Target team hub URL (defaults to MARKOV_URL).")
    ] = None,
    hub_token: Annotated[
        str | None,
        typer.Option("--hub-token", envvar="MARKOV_TOKEN", help="Hub personal API token."),
    ] = None,
    key: Annotated[
        str | None,
        typer.Option("--key", help="Explicit Idempotency-Key (8–100 chars) for resumable retries."),
    ] = None,
    expected_preview: Annotated[
        str | None,
        typer.Option(
            "--preview-sha256",
            help="Require the server preview hash to match an earlier `markov share preview`.",
        ),
    ] = None,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Confirm promoting the exact preview without prompting."),
    ] = False,
    acknowledge_warnings: Annotated[
        bool,
        typer.Option(
            "--acknowledge-warnings",
            help="Proceed after reviewing secret scan warnings from preview.",
        ),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON instead of text.")] = False,
) -> None:
    """Preview, confirm, and idempotently promote selected local work to the team hub."""
    db_path = _resolve_local_db(local_db)
    with MarkovClient(url=hub_url, token=hub_token) as client:
        project_state = client.get(f"/projects/{quote(project, safe='')}")
        bundle = build_promotion_bundle(
            db_path,
            workspace_id=workspace,
            checkpoint_refs=checkpoint,
            all_checkpoints=all_checkpoints,
            include_decisions=include_decisions,
            include_evidence=include_evidence,
            agent_map_flags=map_agent,
            hub_agents=project_state.get("agents", []),
            title=title,
            goal=goal,
            private=private,
            source_instance_id_override=source_instance_id,
        )
        preview = client.post(f"/projects/{quote(project, safe='')}/promotions/preview", bundle)
        preview_hash = str(preview["preview_sha256"])
        if expected_preview and expected_preview != preview_hash:
            raise ClientError(
                "The promotion bundle changed since your earlier preview. Re-run `markov share preview`."
            )
        if not as_json:
            _render_preview(preview)
        if preview.get("warnings") and not acknowledge_warnings:
            raise ClientError(
                "Promotion paused due to potential secret warnings. Inspect the local files and "
                "re-run with --acknowledge-warnings if sharing is intended."
            )
        if not yes and not typer.confirm("Promote this exact previewed bundle to the team hub?"):
            raise typer.Exit()

        request_key, reused_saved_key = _load_or_save_resume_key(
            client.url, project, bundle, preview_hash, key
        )
        payload = {
            **bundle,
            "preview_sha256": preview_hash,
            "acknowledge_warnings": acknowledge_warnings,
        }
        try:
            result = client.post(
                f"/projects/{quote(project, safe='')}/promotions",
                payload,
                key=request_key,
            )
        except ClientError as error:
            if error.status == 0 or error.status >= 500:
                raise ClientError(
                    f"{error} Promotion delivery is unconfirmed. Re-run the unchanged command "
                    f"(or pass --key {request_key}) to resume with zero duplicates.",
                    error.status,
                    error.code,
                ) from error
            raise

        _clear_resume_key(client.url, project, bundle)
        if as_json:
            _emit_json(
                {"idempotency_key": request_key, "reused_resume_key": reused_saved_key, **result}
            )
        else:
            ws = result["workspace"]
            status_note = (
                "idempotent replay (no duplicates)"
                if result.get("replayed")
                else "resumed cleanly"
                if result.get("resumed")
                else "completed"
            )
            console.print(
                f"[green]Promotion {status_note}.[/green] "
                f"Hub exploration: {ws['id']} ({escape(str(ws['title']))})"
            )
            console.print(
                f"Promoted {len(result['promoted_checkpoints'])} checkpoint(s), "
                f"skipped {len(result['skipped_checkpoints'])} already-promoted, "
                f"{len(result['promoted_decisions'])} decision(s), "
                f"{len(result['promoted_evidence'])} evidence item(s)."
            )
            console.print(f"Idempotency-Key: {request_key}")


@app.command("status")
def share_status(
    project: Annotated[
        str | None, typer.Option("--project", "-p", help="Target hub project ID.")
    ] = None,
    hub_workspace: Annotated[
        str | None,
        typer.Option("--hub-workspace", help="Query a specific hub exploration ID directly."),
    ] = None,
    local_db: Annotated[
        Path | None, typer.Option("--local-db", help="Path to local Markov SQLite database.")
    ] = None,
    workspace: Annotated[
        str | None,
        typer.Option(
            "--workspace", "-w", help="Local exploration ID (optional if only one exists)."
        ),
    ] = None,
    source_instance_id: Annotated[
        str | None,
        typer.Option("--source-instance-id", help="Explicit local source instance identifier."),
    ] = None,
    hub_url: Annotated[
        str | None, typer.Option("--hub-url", help="Target team hub URL (defaults to MARKOV_URL).")
    ] = None,
    hub_token: Annotated[
        str | None,
        typer.Option("--hub-token", envvar="MARKOV_TOKEN", help="Hub personal API token."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON instead of text.")] = False,
) -> None:
    """Inspect hub promotion link status for a local or hub exploration."""
    with MarkovClient(url=hub_url, token=hub_token) as client:
        if hub_workspace:
            result = client.get(f"/workspaces/{quote(hub_workspace, safe='')}/promotion")
            if as_json:
                _emit_json(result)
                return
            if not result.get("promoted"):
                console.print("This hub exploration has no local promotion provenance.")
                return
            link = result["link"]
            console.print(
                f"[bold]Linked hub exploration:[/bold] {result['workspace_id']} "
                f"({len(result['checkpoints'])} promoted checkpoint(s))"
            )
            if link:
                console.print(
                    f"Source: {link['source_instance_id']} / {link['source_workspace_id']}"
                )
            return

        if not project:
            raise ClientError("Supply --project PROJECT_ID (or --hub-workspace WORKSPACE_ID).")
        db_path = _resolve_local_db(local_db)
        conn = _open_readonly(db_path)
        try:
            ws = _select_local_workspace(conn, workspace)
            ws_id = str(ws["id"])
            src_instance = _source_instance_id(db_path, str(ws["tenant_id"]), source_instance_id)
            local_cps = [
                {"id": str(r["id"]), "sequence": int(r["sequence"]), "title": str(r["title"])}
                for r in conn.execute(
                    "SELECT id, sequence, title FROM checkpoints "
                    "WHERE workspace_id = ? ORDER BY sequence ASC",
                    (ws_id,),
                ).fetchall()
            ]
        finally:
            conn.close()

        query = urlencode({"source_instance_id": src_instance, "source_workspace_id": ws_id})
        links = client.get(f"/projects/{quote(project, safe='')}/promotions?{query}")
        link = links[0] if links else None
        promoted_map = link["promoted_checkpoint_map"] if link else {}
        unpromoted = [cp for cp in local_cps if cp["id"] not in promoted_map]
        payload = {
            "source_instance_id": src_instance,
            "source_workspace_id": ws_id,
            "linked": link is not None,
            "link": link,
            "local_checkpoints": len(local_cps),
            "promoted_checkpoints": len(promoted_map),
            "unpromoted_checkpoints": unpromoted,
        }
        if as_json:
            _emit_json(payload)
            return
        if not link:
            console.print(
                f"Not yet promoted to project {project}. "
                f"Local exploration {ws_id} has {len(local_cps)} checkpoint(s)."
            )
            return
        table = Table(title="Local-to-group promotion status")
        table.add_column("Field")
        table.add_column("Value")
        table.add_row("Source instance", src_instance)
        table.add_row("Source exploration", ws_id)
        table.add_row("Hub exploration", f"{link['workspace_id']} ({link.get('workspace_title')})")
        table.add_row("Hub status", str(link.get("workspace_status")))
        table.add_row("Checkpoints promoted", f"{len(promoted_map)} / {len(local_cps)}")
        table.add_row("Unpromoted checkpoints", str(len(unpromoted)))
        table.add_row("Mapped agents", str(len(link.get("agent_map") or {})))
        console.print(table)
