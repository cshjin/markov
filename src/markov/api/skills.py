from fastapi import APIRouter

from markov.api.dependencies import DB, Human
from markov.policy import agent_access, skill_access, skill_version_access
from markov.skills import (
    AgentSkillsUpdate,
    SkillCreate,
    SkillVersionCreate,
    agent_skills,
    create_skill,
    project_skills,
    publish_version,
    set_agent_skills,
    skill_view,
    version_view,
)

router = APIRouter(prefix="/v1", tags=["skills"])


@router.get("/projects/{project_id}/skills")
def list_skills(project_id: str, user: Human, db: DB) -> list[dict]:
    return project_skills(db, user.id, project_id)


@router.post("/projects/{project_id}/skills", status_code=201)
def create(project_id: str, data: SkillCreate, user: Human, db: DB) -> dict:
    return skill_view(db, create_skill(db, user.id, project_id, data), versions=True)


@router.get("/skills/{skill_id}")
def detail(skill_id: str, user: Human, db: DB) -> dict:
    return skill_view(db, skill_access(db, user.id, skill_id), versions=True)


@router.post("/skills/{skill_id}/versions", status_code=201)
def publish(skill_id: str, data: SkillVersionCreate, user: Human, db: DB) -> dict:
    return version_view(publish_version(db, user.id, skill_id, data))


@router.get("/skill-versions/{version_id}")
def version(version_id: str, user: Human, db: DB) -> dict:
    return version_view(skill_version_access(db, user.id, version_id))


@router.get("/agents/{agent_id}/skills")
def bound(agent_id: str, user: Human, db: DB) -> list[dict]:
    return agent_skills(db, agent_access(db, user.id, agent_id))


@router.put("/agents/{agent_id}/skills")
def bind(agent_id: str, data: AgentSkillsUpdate, user: Human, db: DB) -> list[dict]:
    return set_agent_skills(db, user.id, agent_id, data)
