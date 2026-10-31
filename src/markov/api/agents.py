import secrets
import time

from fastapi import APIRouter, Request
from sqlalchemy import select

from markov.api.dependencies import DB, Config, Human
from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.models import Agent, Credential, Enrollment, Project, ProjectMember, Runner, User
from markov.policy import agent_access, project_access
from markov.schemas import AgentCreate, AgentUpdate, RunnerEnroll
from markov.security import canonical_hash, issue_credential, sha256
from markov.views import agent_view, runner_view

router = APIRouter(prefix="/v1", tags=["agents and runners"])


@router.post("/agents", status_code=201)
def create_agent(data: AgentCreate, user: Human, db: DB, config: Config) -> dict:
    project = project_access(db, user.id, data.project_id)
    person_handle = db.scalar(
        select(User.id)
        .join(ProjectMember, ProjectMember.user_id == User.id)
        .where(ProjectMember.project_id == project.id, User.handle == data.handle)
    )
    if person_handle or db.scalar(
        select(Agent.id).where(Agent.project_id == project.id, Agent.handle == data.handle)
    ):
        raise conflict("A person or agent in this project already uses this handle.")
    agent = persist(db, Agent(**data.model_dump(), tenant_id=project.tenant_id, owner_id=user.id))
    emit(
        db,
        project,
        "agent.created",
        f"Connected @{agent.handle}",
        user.id,
        refs={"agent_id": agent.id},
    )
    return agent_view(db, agent, user.id, config)


@router.patch("/agents/{agent_id}")
def update_agent(agent_id: str, data: AgentUpdate, user: Human, db: DB, config: Config) -> dict:
    agent = agent_access(db, user.id, agent_id, owner=True)
    db.refresh(agent, with_for_update=True)
    for key, value in data.model_dump(exclude_none=True).items():
        setattr(agent, key, value)
    project = db.get(Project, agent.project_id)
    assert project is not None
    emit(
        db,
        project,
        "agent.updated",
        f"Updated @{agent.handle}'s delegation",
        user.id,
        refs={"agent_id": agent.id},
    )
    return agent_view(db, agent, user.id, config)


@router.post("/agents/{agent_id}/enrollments", status_code=201)
def create_enrollment(agent_id: str, user: Human, db: DB) -> dict:
    agent = agent_access(db, user.id, agent_id, owner=True)
    token = secrets.token_urlsafe(32)
    enrollment = persist(
        db,
        Enrollment(
            tenant_id=agent.tenant_id,
            project_id=agent.project_id,
            agent_id=agent.id,
            owner_id=user.id,
            token_hash=sha256(token),
            expires_at=time.time() + 600,
        ),
    )
    return {"enrollment_token": token, "expires_at": enrollment.expires_at, "agent_id": agent.id}


@router.post("/runners/enroll", status_code=201)
def enroll_runner(data: RunnerEnroll, db: DB, config: Config, request: Request) -> dict:
    request.app.state.limiter.check(
        f"enroll:{request.client.host if request.client else 'local'}", 15
    )
    enrollment = db.scalar(
        select(Enrollment)
        .where(Enrollment.token_hash == sha256(data.enrollment_token))
        .with_for_update()
    )
    if not enrollment or enrollment.used or enrollment.expires_at <= time.time():
        raise Problem(
            401, "ENROLLMENT_EXPIRED", "This one-use enrollment token is invalid or expired."
        )
    agent = agent_access(db, enrollment.owner_id, enrollment.agent_id, owner=True)
    if data.adapter == "openai" and data.recipes:
        raise Problem(
            422, "INVALID_CAPABILITIES", "A shared-only model runner cannot also execute recipes."
        )
    if data.adapter == "recipes" and not data.recipes:
        raise Problem(422, "INVALID_CAPABILITIES", "Enroll at least one locally configured recipe.")
    recipes = []
    seen = set()
    for recipe in data.recipes:
        if recipe.id in seen:
            raise Problem(422, "DUPLICATE_RECIPE", "Recipe IDs must be unique.")
        seen.add(recipe.id)
        definition = recipe.model_dump()
        recipes.append({**definition, "sha256": canonical_hash(definition)})
    runner = persist(
        db,
        Runner(
            tenant_id=agent.tenant_id,
            project_id=agent.project_id,
            agent_id=agent.id,
            owner_id=agent.owner_id,
            name=data.name,
            platform=data.platform,
            adapter=data.adapter,
            capabilities=["analyze"] if data.adapter == "openai" else ["recipe"],
            recipes=recipes,
        ),
    )
    enrollment.used = True
    token, credential = issue_credential(
        db, agent.owner_id, "runner", data.name, 30 * 86400, runner.id
    )
    project = db.get(Project, agent.project_id)
    assert project is not None
    emit(
        db,
        project,
        "runner.enrolled",
        f"Enrolled {runner.name} for @{agent.handle}",
        agent.owner_id,
        refs={
            "runner_id": runner.id,
            "agent_id": agent.id,
            "profile": "owner_managed" if data.adapter == "recipes" else "shared_only",
        },
    )
    return {
        "runner": runner_view(runner, config),
        "token": token,
        "expires_at": credential.expires_at,
    }


@router.post("/runners/{runner_id}/revoke")
def revoke_runner(runner_id: str, user: Human, db: DB) -> dict:
    runner = db.get(Runner, runner_id)
    if not runner:
        raise not_found()
    agent_access(db, user.id, runner.agent_id, owner=True)
    if runner.adapter == "hosted":
        raise Problem(422, "PAUSE_AGENT", "Pause the agent to stop its hosted execution endpoint.")
    runner.status = "revoked"
    for credential in db.scalars(select(Credential).where(Credential.runner_id == runner.id)):
        credential.revoked_at = time.time()
    project = db.get(Project, runner.project_id)
    assert project is not None
    emit(
        db,
        project,
        "runner.revoked",
        f"Revoked {runner.name}",
        user.id,
        refs={"runner_id": runner.id},
    )
    return {"ok": True}
