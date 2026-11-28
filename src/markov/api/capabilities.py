from fastapi import APIRouter

from markov.api.dependencies import DB, Config, Human
from markov.capabilities import (
    CapabilityCreate,
    capability_catalog,
    capability_version_view,
    publish_capability,
)
from markov.policy import capability_access

router = APIRouter(prefix="/v1", tags=["research capabilities"])


@router.get("/projects/{project_id}/capabilities")
def catalog(project_id: str, user: Human, db: DB, config: Config) -> dict:
    return capability_catalog(db, user.id, project_id, config)


@router.post("/projects/{project_id}/capabilities", status_code=201)
def publish(project_id: str, data: CapabilityCreate, user: Human, db: DB) -> dict:
    return capability_version_view(publish_capability(db, user.id, project_id, data))


@router.get("/capabilities/{capability_id}")
def detail(capability_id: str, user: Human, db: DB) -> dict:
    return capability_version_view(capability_access(db, user.id, capability_id))
