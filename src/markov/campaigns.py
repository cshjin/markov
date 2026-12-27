"""Finite plans with atomic approval/reservation; units are never mixed."""

import time
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from markov.db import persist
from markov.errors import Problem, conflict
from markov.events import emit
from markov.models import (
    BudgetReservation,
    Campaign,
    InboxItem,
    ResearchPublication,
    ResearchRun,
    RunAttempt,
    Runner,
    Workspace,
)
from markov.policy import (
    lock_project_no_key_update,
    pairing_access,
    research_access,
    workspace_access,
)
from markov.research import confirmed, publication_ref
from markov.research_runs import create_run, run_view
from markov.security import canonical_hash
from markov.studio_schemas import BudgetUnit, CampaignCreate, RunCreate
from markov.tasks import scope_fields
from markov.views import record


def stale_inputs(db: Session, publication: ResearchPublication) -> list[str]:
    stale: list[str] = []
    pending = [publication_ref(publication)]
    visited: set[str] = set()
    while pending:
        ref = pending.pop()
        if ref["id"] in visited:
            continue
        visited.add(ref["id"])
        if len(visited) > 2000:
            return sorted(set(stale + ["dependency_scan_limit"]))
        if ref["kind"] == "code_checkpoint":
            space = db.get(Workspace, publication.workspace_id)
            assert space is not None
            if space.current_checkpoint_id != ref["id"]:
                stale.append(ref["id"])
            continue
        source = db.get(ResearchPublication, ref["id"])
        if source and source.workspace_id == publication.workspace_id:
            pending.extend(source.input_refs)
        if source and db.scalar(
            select(ResearchPublication.id)
            .where(
                ResearchPublication.workspace_id == source.workspace_id,
                ResearchPublication.kind == source.kind,
                ResearchPublication.key == source.key,
                ResearchPublication.version > source.version,
            )
            .limit(1)
        ):
            stale.append(source.id)
    return sorted(set(stale))


def create_campaign(db: Session, user_id: str, space_id: str, data: CampaignCreate) -> Campaign:
    # Check read access first, then lock Project (FOR NO KEY UPDATE) -> Pairing -> Workspace
    # to match the global lock hierarchy and serialize against emergency stops.
    space_preview = workspace_access(db, user_id, space_id)
    lock_project_no_key_update(db, space_preview.project_id)
    operation = "submit_job" if data.facility else "local_compute"
    pairing = pairing_access(db, user_id, data.pairing_id, action=operation, lock=True)
    pairing_access(db, user_id, data.pairing_id, action="publish_result")
    if pairing.workspace_id != space_id:
        raise Problem(404, "NOT_FOUND", "The pairing is outside this research space.")
    locked_space = db.scalar(
        select(Workspace)
        .where(Workspace.id == space_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if not locked_space:
        raise Problem(404, "NOT_FOUND", "The research space is unavailable.")
    space = workspace_access(db, user_id, locked_space.id)
    if space.status == "archived":
        raise conflict("Reopen this exploration before proposing a campaign.")
    if not time.time() < data.expires_at <= pairing.expires_at:
        raise Problem(
            422, "INVALID_EXPIRY", "A campaign must expire within its pairing's authorization."
        )
    planned: dict[BudgetUnit, Decimal] = {unit: Decimal(0) for unit in data.budget_limits}
    runs = []
    facility = None
    if data.facility:
        if "node_hours" not in data.budget_limits or (
            data.facility.gpus_per_node and "gpu_hours" not in data.budget_limits
        ):
            raise Problem(
                422,
                "BUDGET_UNKNOWN",
                "Facility plans require node_hours and, for GPU jobs, gpu_hours limits.",
            )
        runner = db.get(Runner, pairing.runner_id)
        profile = (
            next((p for p in runner.facility_profiles if p["id"] == data.facility.profile_id), None)
            if runner
            else None
        )
        if not profile or not runner or runner.adapter != "slurm":
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "Select a facility profile enrolled by this pairing's owner.",
            )
        resources = data.facility
        if (
            resources.nodes > profile["max_nodes"]
            or resources.walltime_seconds > profile["max_walltime_seconds"]
            or resources.gpus_per_node > profile["max_gpus_per_node"]
        ):
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "Requested resources exceed the enrolled facility profile.",
            )
        facility = {"profile": profile, "resources": resources.model_dump()}
    for item in data.runs:
        spec = research_access(db, user_id, item.spec_id, workspace_id=space.id, kind="spec")
        for unit in data.budget_limits:
            if unit not in item.estimates:
                raise Problem(
                    422, "BUDGET_UNKNOWN", "Every bounded unit needs an explicit per-run estimate."
                )
            planned[unit] += Decimal(str(item.estimates[unit]))
        if facility:
            requested = data.facility
            assert requested
            requested_hours = requested.nodes * requested.walltime_seconds / 3600
            if item.estimates.get("node_hours", -1) < requested_hours:
                raise Problem(
                    422,
                    "BUDGET_UNKNOWN",
                    "Reserve at least the requested nodes × walltime in node_hours.",
                )
            if (
                requested.gpus_per_node
                and item.estimates.get("gpu_hours", -1) < requested_hours * requested.gpus_per_node
            ):
                raise Problem(
                    422, "BUDGET_UNKNOWN", "Reserve requested GPU walltime separately in gpu_hours."
                )
        runs.append({"spec": publication_ref(spec), "estimates": item.estimates})
    if any(total > Decimal(str(data.budget_limits[unit])) for unit, total in planned.items()):
        raise Problem(409, "BUDGET_EXCEEDED", "The finite plan exceeds a resource budget.")
    manifest = {
        "schema_version": "1.0",
        "workspace_id": space.id,
        "pairing_id": pairing.id,
        "pairing_sha256": pairing.manifest_sha256,
        "pairing_version": pairing.version,
        "execution_owner_id": pairing.owner_id,
        "runner_id": pairing.runner_id,
        "operation": operation,
        "facility": facility,
        "runs": runs,
        "budget_limits": data.budget_limits,
        "max_runs": len(runs),
        "max_concurrent": data.max_concurrent,
        "max_failure_fraction": data.max_failure_fraction,
        "expires_at": data.expires_at,
        "allow_superseded_inputs": data.allow_superseded_inputs,
    }
    digest = canonical_hash(manifest)
    existing = db.scalar(
        select(Campaign).where(
            Campaign.workspace_id == space.id,
            Campaign.requester_id == user_id,
            Campaign.title == data.title,
            Campaign.manifest_sha256 == digest,
        )
    )
    if existing:
        return existing
    campaign = persist(
        db,
        Campaign(
            **scope_fields(space),
            requester_id=user_id,
            owner_id=pairing.owner_id,
            pairing_id=pairing.id,
            title=data.title,
            manifest=manifest,
            manifest_sha256=digest,
            expires_at=data.expires_at,
        ),
    )
    emit(
        db,
        space,
        "research.campaign.proposed",
        f"Proposed campaign: {data.title}",
        user_id,
        refs={"campaign_id": campaign.id, "manifest_sha256": campaign.manifest_sha256},
        notify=[("human", pairing.owner_id)],
        inbox_kind="approval",
    )
    return campaign


def check_plan(db: Session, campaign: Campaign) -> None:
    if canonical_hash(campaign.manifest) != campaign.manifest_sha256:
        raise Problem(
            409,
            "INPUT_INTEGRITY_ERROR",
            "The approved campaign manifest failed its content integrity check.",
        )
    pairing = pairing_access(
        db, campaign.owner_id, campaign.pairing_id, action=campaign.manifest["operation"], lock=True
    )
    workspace_access(db, campaign.requester_id, campaign.workspace_id)
    if (pairing.version, pairing.manifest_sha256) != (
        campaign.manifest["pairing_version"],
        campaign.manifest["pairing_sha256"],
    ):
        raise conflict("Pairing authorization changed; propose and approve a new exact plan.")
    if campaign.expires_at <= time.time():
        raise Problem(409, "CAMPAIGN_EXPIRED", "The campaign's time limit has elapsed.")
    for item in campaign.manifest["runs"]:
        spec = research_access(
            db,
            campaign.owner_id,
            item["spec"]["id"],
            workspace_id=campaign.workspace_id,
            kind="spec",
        )
        if spec.sha256 != item["spec"]["sha256"]:
            raise conflict("The frozen experiment specification failed its integrity check.")
        if not campaign.manifest["allow_superseded_inputs"] and stale_inputs(db, spec):
            raise conflict(
                "An input has been superseded. Create a fresh plan or explicitly acknowledge the frozen old inputs."
            )
        for ref in spec.input_refs:
            if ref["kind"] in {"contract", "problem", "metric"}:
                definition = research_access(
                    db, campaign.owner_id, ref["id"], workspace_id=campaign.workspace_id
                )
                if not confirmed(db, definition):
                    raise Problem(
                        409,
                        "SCIENTIFIC_CONFIRMATION_REQUIRED",
                        "Confirm the exact contract, problem and metric definitions before executing.",
                    )


def approve_campaign(db: Session, campaign: Campaign, digest: str) -> Campaign:
    if digest != campaign.manifest_sha256:
        raise conflict("Approve the exact action manifest hash shown in the plan.")
    if campaign.approved_at:
        return campaign
    if campaign.status != "proposed":
        raise conflict("Only a proposed campaign can be approved.")
    check_plan(db, campaign)
    # Caller holds the campaign row. Approval, all runs and reservations commit together.
    for index, planned in enumerate(campaign.manifest["runs"]):
        run = create_run(
            db,
            campaign.requester_id,
            campaign.workspace_id,
            RunCreate(spec_id=planned["spec"]["id"], title=f"{campaign.title} · {index + 1}"),
            f"campaign:{campaign.id}:{index}",
        )
        run.status = "ready"
        persist(
            db,
            BudgetReservation(
                tenant_id=campaign.tenant_id,
                project_id=campaign.project_id,
                workspace_id=campaign.workspace_id,
                campaign_id=campaign.id,
                run_id=run.id,
                estimates=planned["estimates"],
            ),
        )
    campaign.status = "active"
    campaign.version += 1
    campaign.approved_by = campaign.owner_id
    campaign.approved_at = time.time()
    close_campaign_inbox(db, campaign)
    space = workspace_access(db, campaign.owner_id, campaign.workspace_id)
    emit(
        db,
        space,
        "research.campaign.approved",
        f"Approved campaign: {campaign.title}",
        campaign.owner_id,
        refs={"campaign_id": campaign.id, "manifest_sha256": digest},
    )
    return campaign


def close_campaign_inbox(db: Session, campaign: Campaign) -> None:
    db.execute(
        update(InboxItem)
        .where(
            InboxItem.workspace_id == campaign.workspace_id,
            InboxItem.kind == "approval",
            InboxItem.refs["campaign_id"].as_string() == campaign.id,
            InboxItem.resolved_at.is_(None),
        )
        .values(resolved_at=time.time())
        .execution_options(synchronize_session="fetch")
    )


def reservations(db: Session, campaign_id: str) -> list[BudgetReservation]:
    return list(
        db.scalars(select(BudgetReservation).where(BudgetReservation.campaign_id == campaign_id))
    )


def budget_view(db: Session, campaign: Campaign) -> dict[str, Any]:
    rows = reservations(db, campaign.id)
    units = set(campaign.manifest["budget_limits"])
    for row in rows:
        units.update(row.estimates)
        units.update(row.actual or {})
    totals = {}
    for unit in sorted(units):
        actual = sum(Decimal(str((r.actual or {}).get(unit, 0) or 0)) for r in rows)
        reserved = sum(
            Decimal(str(r.estimates.get(unit, 0)))
            for r in rows
            if r.status in {"reserved", "unknown"} and (r.actual or {}).get(unit) is None
        )
        unknown = sum(
            1
            for r in rows
            if r.status in {"unknown", "settled"} and (r.actual or {}).get(unit) is None
        )
        known = sum(1 for r in rows if (r.actual or {}).get(unit) is not None)
        planned = sum(
            Decimal(str(item["estimates"].get(unit, 0))) for item in campaign.manifest["runs"]
        )
        limit = campaign.manifest["budget_limits"].get(unit)
        totals[unit] = {
            "planned": float(planned),
            "reserved": float(reserved),
            "actual": None if unknown and not known else float(actual),
            "unknown_runs": unknown,
            "limit": limit,
            "exceeded": limit is not None and actual + reserved > Decimal(str(limit)),
        }
    return totals


def settle_reservation(db: Session, run: ResearchRun, usage: dict[str, Any]) -> None:
    reservation = db.scalar(select(BudgetReservation).where(BudgetReservation.run_id == run.id))
    if not reservation:
        return
    reservation.actual = usage
    reservation.status = (
        "unknown" if any(usage.get(unit) is None for unit in reservation.estimates) else "settled"
    )


def stop_reason(db: Session, campaign: Campaign) -> str | None:
    if campaign.status != "active":
        return f"Campaign is {campaign.status}."
    if campaign.expires_at <= time.time():
        return "Campaign time limit reached."
    if any(value["exceeded"] for value in budget_view(db, campaign).values()):
        return "Observed usage and outstanding reservations exceed the budget."
    attempts = list(
        db.scalars(
            select(RunAttempt)
            .join(BudgetReservation, BudgetReservation.run_id == RunAttempt.run_id)
            .where(
                BudgetReservation.campaign_id == campaign.id,
                RunAttempt.finished_at.is_not(None),
            )
        )
    )
    failures = sum(
        a.execution_status != "completed"
        or a.validity_status == "invalid"
        or a.parse_status == "failed"
        or a.collection_status == "missing"
        for a in attempts
    )
    if attempts and failures / len(attempts) > campaign.manifest["max_failure_fraction"]:
        return "Campaign failure-fraction stop condition reached."
    return None


def campaign_view(db: Session, campaign: Campaign) -> dict[str, Any]:
    rows = reservations(db, campaign.id)
    return {
        **record(campaign),
        "budgets": budget_view(db, campaign),
        "stop_reason": stop_reason(db, campaign),
        "runs": [run_view(db, run) for row in rows if (run := db.get(ResearchRun, row.run_id))],
    }
