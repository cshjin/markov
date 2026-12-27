from typing import Literal

from fastapi import APIRouter, Query, Request
from sqlalchemy import select

from markov.api.dependencies import DB, Human, Version
from markov.campaigns import (
    approve_campaign,
    campaign_view,
    close_campaign_inbox,
    create_campaign,
    reservations,
)
from markov.errors import Problem, conflict
from markov.events import emit
from markov.models import Campaign, ResearchRun
from markov.policy import campaign_access, lock_project_no_key_update, workspace_access
from markov.studio_schemas import CampaignApprove, CampaignCreate

router = APIRouter(prefix="/v1", tags=["research campaigns"])


@router.post("/workspaces/{workspace_id}/research/campaigns", status_code=201)
def post_campaign(workspace_id: str, data: CampaignCreate, user: Human, db: DB) -> dict:
    return campaign_view(db, create_campaign(db, user.id, workspace_id, data))


@router.get("/workspaces/{workspace_id}/research/campaigns")
def list_campaigns(
    workspace_id: str,
    user: Human,
    db: DB,
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[dict]:
    space = workspace_access(db, user.id, workspace_id)
    return [
        campaign_view(db, c)
        for c in db.scalars(
            select(Campaign)
            .where(
                Campaign.workspace_id == space.id,
                Campaign.tenant_id == space.tenant_id,
                Campaign.project_id == space.project_id,
            )
            .order_by(Campaign.created_at.desc(), Campaign.id)
            .offset(offset)
            .limit(limit)
        )
    ]


@router.get("/research/campaigns/{campaign_id}")
def get_campaign(campaign_id: str, user: Human, db: DB) -> dict:
    return campaign_view(db, campaign_access(db, user.id, campaign_id))


@router.post("/research/campaigns/{campaign_id}/approve")
def approve(campaign_id: str, data: CampaignApprove, user: Human, db: DB, request: Request) -> dict:
    # Pre-check access unlocked, then lock Project (FOR NO KEY UPDATE) BEFORE Campaign so
    # concurrent emergency stop / suspension cannot be bypassed and lock order stays strictly acyclic.
    preview = campaign_access(db, user.id, campaign_id, owner=True, lock=False)
    if request.headers.get("x-markov-client") == "mcp":
        raise Problem(
            403, "HUMAN_APPROVAL_REQUIRED", "Approve this execution plan from the web or human CLI."
        )
    lock_project_no_key_update(db, preview.project_id)
    campaign = campaign_access(db, user.id, preview.id, owner=True, lock=True)
    return campaign_view(db, approve_campaign(db, campaign, data.manifest_sha256))


@router.post("/research/campaigns/{campaign_id}/{action}")
def control_campaign(
    campaign_id: str,
    action: Literal["pause", "resume", "stop"],
    user: Human,
    db: DB,
    version: Version,
) -> dict:
    if action == "resume":
        preview = campaign_access(db, user.id, campaign_id, owner=True, lock=False)
        lock_project_no_key_update(db, preview.project_id)
        campaign = campaign_access(db, user.id, preview.id, owner=True, lock=True)
    else:
        campaign = campaign_access(db, user.id, campaign_id, owner=True, lock=True)
    if campaign.version != version or campaign.status == "stopped":
        raise conflict("Refresh this campaign. A stopped plan cannot be restarted.")
    if (action == "pause" and campaign.status != "active") or (
        action == "resume" and campaign.status != "paused"
    ):
        raise conflict("Pause an active campaign or resume a paused one.")
    if action == "resume" and not campaign.approved_at:
        raise conflict("Approve the proposed plan before it can run.")
    campaign.status = {"pause": "paused", "resume": "active", "stop": "stopped"}[action]
    campaign.version += 1
    if action == "stop":
        close_campaign_inbox(db, campaign)
        for reservation in reservations(db, campaign.id):
            run = db.get(ResearchRun, reservation.run_id, with_for_update=True)
            if run and run.status == "ready":
                run.status = "cancelled"
                run.version += 1
                reservation.status = "released"
    space = workspace_access(db, user.id, campaign.workspace_id)
    emit(
        db,
        space,
        f"research.campaign.{campaign.status}",
        f"Campaign {campaign.status}: {campaign.title}",
        user.id,
        refs={"campaign_id": campaign.id, "running_jobs_cancelled": False},
    )
    return campaign_view(db, campaign)
