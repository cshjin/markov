import time
from typing import Literal

from fastapi import APIRouter
from sqlalchemy import select

from markov.api.dependencies import DB, Config, Endpoint, Human, StopAckEndpoint, Version
from markov.db import persist
from markov.errors import Problem, conflict
from markov.events import emit
from markov.models import Agent, Pairing, Runner, WorkingCopy, Workspace
from markov.policy import (
    active_runner,
    lock_project_no_key_update,
    lock_runner_identity,
    pairing_access,
    project_access,
    working_copy_access,
    workspace_access,
)
from markov.security import canonical_hash
from markov.studio_schemas import PairingCreate, PairingPreview, WorkingCopyCreate
from markov.tasks import scope_fields
from markov.views import record

router = APIRouter(prefix="/v1", tags=["research pairings"])


@router.get("/working-copies")
def list_copies(project_id: str, user: Human, db: DB) -> list[dict]:
    project = project_access(db, user.id, project_id)
    return [
        record(copy)
        for copy in db.scalars(
            select(WorkingCopy)
            .where(
                WorkingCopy.project_id == project.id,
                WorkingCopy.tenant_id == project.tenant_id,
                WorkingCopy.owner_id == user.id,
            )
            .order_by(WorkingCopy.created_at)
            .limit(200)
        )
    ]


@router.post("/working-copies", status_code=201)
def create_copy(data: WorkingCopyCreate, user: Human, db: DB) -> dict:
    runner = active_runner(db, user.id, data.runner_id)
    existing = db.scalar(
        select(WorkingCopy).where(
            WorkingCopy.runner_id == runner.id,
            WorkingCopy.opaque_ref == data.opaque_ref,
        )
    )
    if existing:
        if (existing.label, existing.baseline) != (data.label, data.baseline):
            raise conflict("Register a new working-copy reference when its binding changes.")
        return record(existing)
    return record(
        persist(
            db,
            WorkingCopy(
                tenant_id=runner.tenant_id,
                project_id=runner.project_id,
                owner_id=user.id,
                **data.model_dump(),
            ),
        )
    )


def preview(data: PairingPreview, user_id: str, db: DB) -> dict:
    space = workspace_access(db, user_id, data.workspace_id)
    copy = working_copy_access(db, user_id, data.working_copy_id)
    runner = active_runner(db, user_id, copy.runner_id)
    if (copy.tenant_id, copy.project_id) != (space.tenant_id, space.project_id):
        raise Problem(404, "NOT_FOUND", "The working copy is unavailable in this research space.")
    if not time.time() < data.expires_at <= time.time() + 30 * 86400:
        raise Problem(422, "INVALID_EXPIRY", "Choose an expiry within the next 30 days.")
    if len(set(data.actions)) != len(data.actions):
        raise Problem(422, "INVALID_SCOPE", "Pairing actions must be distinct.")
    if not set(data.actions) <= set(runner.capabilities):
        raise Problem(
            422,
            "CAPABILITY_UNAVAILABLE",
            "Choose only capabilities declared by this execution endpoint.",
        )
    if set(data.actions) & {"local_compute", "submit_job", "cancel_job"} and runner.adapter in {
        "openai",
        "hosted",
    }:
        raise Problem(
            422, "CAPABILITY_UNAVAILABLE", "Shared-only model runners cannot execute computations."
        )
    manifest = {
        "schema_version": "1.0",
        "workspace_id": space.id,
        "workspace_version": space.version,
        "working_copy_id": copy.id,
        "runner_id": runner.id,
        "owner_id": user_id,
        "baseline": copy.baseline,
        "actions": sorted(data.actions),
        "expires_at": data.expires_at,
        "profile": "shared_only" if runner.adapter in {"openai", "hosted"} else "owner_managed",
    }
    return {"manifest": manifest, "manifest_sha256": canonical_hash(manifest)}


@router.post("/pairings/preview")
def preview_pairing(data: PairingPreview, user: Human, db: DB) -> dict:
    return preview(data, user.id, db)


@router.post("/pairings", status_code=201)
def create_pairing(data: PairingCreate, user: Human, db: DB) -> dict:
    # Check read access unlocked first so outsiders receive 404 before locking rows.
    space_preview = workspace_access(db, user.id, data.workspace_id)
    copy = working_copy_access(db, user.id, data.working_copy_id)
    runner_preview = db.get(Runner, copy.runner_id)
    if not runner_preview or runner_preview.owner_id != user.id:
        raise Problem(404, "NOT_FOUND", "The execution endpoint is unavailable.")
    # Lock Project (FOR NO KEY UPDATE) -> Agent -> Runner -> Workspace to match global lock order
    # and serialize against concurrent suspension or project emergency stop.
    lock_project_no_key_update(db, space_preview.project_id)
    db.scalar(
        select(Agent)
        .where(Agent.id == runner_preview.agent_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    db.scalar(
        select(Runner)
        .where(Runner.id == runner_preview.id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    locked_space = db.scalar(
        select(Workspace)
        .where(Workspace.id == data.workspace_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if not locked_space:
        raise Problem(404, "NOT_FOUND", "The research space is unavailable.")
    space = workspace_access(db, user.id, locked_space.id)
    if space.status == "archived":
        raise conflict("Reopen this exploration before authorizing a new pairing.")
    prepared = preview(data, user.id, db)
    if prepared["manifest_sha256"] != data.manifest_sha256:
        raise conflict("The pairing scope changed. Inspect a fresh preview before authorizing.")
    existing = db.scalar(
        select(Pairing).where(
            Pairing.workspace_id == space.id,
            Pairing.manifest_sha256 == data.manifest_sha256,
        )
    )
    if existing:
        return record(existing)
    pairing = persist(
        db,
        Pairing(
            **scope_fields(space),
            working_copy_id=data.working_copy_id,
            runner_id=prepared["manifest"]["runner_id"],
            owner_id=user.id,
            expires_at=data.expires_at,
            **prepared,
        ),
    )
    emit(
        db,
        space,
        "pairing.authorized",
        "Authorized a research working copy",
        user.id,
        refs={"pairing_id": pairing.id, "manifest_sha256": pairing.manifest_sha256},
    )
    return record(pairing)


@router.get("/workspaces/{workspace_id}/pairings")
def list_pairings(workspace_id: str, user: Human, db: DB, config: Config) -> list[dict]:
    workspace_access(db, user.id, workspace_id)
    output = []
    for pairing in db.scalars(
        select(Pairing).where(Pairing.workspace_id == workspace_id).order_by(Pairing.created_at)
    ):
        pairing_access(db, user.id, pairing.id)
        runner = db.get(Runner, pairing.runner_id)
        copy = db.get(WorkingCopy, pairing.working_copy_id)
        assert runner and copy
        output.append(
            {
                **record(pairing),
                "label": copy.label,
                "last_seen": runner.last_seen,
                "online": runner.status == "active"
                and time.time() - runner.last_seen <= config.runner_offline_seconds,
                "runner_status": runner.status,
                "expired": pairing.expires_at <= time.time(),
            }
        )
    return output


@router.post("/pairings/{pairing_id}/{action}")
def change_pairing(
    pairing_id: str,
    action: Literal["pause", "resume", "revoke"],
    user: Human,
    db: DB,
    version: Version,
) -> dict:
    pairing = pairing_access(db, user.id, pairing_id, owner=True, lock=True)
    if pairing.version != version:
        raise conflict("The pairing changed. Refresh its current version.")
    if pairing.status == "revoked":
        raise conflict("A revoked pairing cannot be reactivated. Authorize a new pairing.")
    if action == "resume":
        active_runner(db, user.id, pairing.runner_id)
        if pairing.expires_at <= time.time():
            raise conflict("An expired pairing needs a new authorization.")
    pairing.status = {"pause": "paused", "resume": "active", "revoke": "revoked"}[action]
    pairing.version += 1
    pairing.stop_requested_at = None if action == "resume" else time.time()
    pairing.stop_acknowledged_at = None
    space = workspace_access(db, user.id, pairing.workspace_id)
    emit(
        db,
        space,
        f"pairing.{pairing.status}",
        f"Pairing {pairing.status}",
        user.id,
        refs={"pairing_id": pairing.id, "version": pairing.version},
    )
    return record(pairing)


@router.get("/runner/pairings/{pairing_id}")
def runner_pairing(pairing_id: str, runner: Endpoint, db: DB) -> dict:
    pairing = pairing_access(db, runner.owner_id, pairing_id)
    if pairing.runner_id != runner.id:
        raise Problem(404, "NOT_FOUND", "This pairing belongs to another execution endpoint.")
    return record(pairing)


@router.post("/runner/pairings/{pairing_id}/stopped")
def acknowledge_stop(pairing_id: str, runner: StopAckEndpoint, db: DB, version: Version) -> dict:
    pairing = pairing_access(db, runner.owner_id, pairing_id, lock=True)
    if pairing.runner_id != runner.id:
        raise Problem(404, "NOT_FOUND", "This pairing belongs to another execution endpoint.")
    # Re-check runner under lock (Pairing -> Agent -> Runner order) so a concurrently revoked
    # runner cannot acknowledge a stop, while a non-revoked runner on a paused agent can.
    lock_runner_identity(db, runner, allow_paused=True)
    if pairing.version != version or pairing.status == "active":
        raise conflict("No current stop request matches this acknowledgement.")
    pairing.stop_acknowledged_at = pairing.stop_acknowledged_at or time.time()
    return record(pairing)
