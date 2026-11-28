"""Capability discovery describes available functions; it never grants execution authority."""

import time
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from markov.config import Settings
from markov.db import persist
from markov.errors import Problem, conflict
from markov.events import emit
from markov.models import CapabilityVersion, Runner
from markov.policy import project_access
from markov.schemas import Input
from markov.security import canonical_hash
from markov.views import record


class CapabilityCreate(Input):
    key: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,79}$")
    title: str = Field(min_length=1, max_length=180)
    category: Literal[
        "analysis", "compute", "visualization", "knowledge", "notebook", "application"
    ]
    provider: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=4000)
    launch_url: str = Field(max_length=2000)
    enabled: bool = True
    previous_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")

    @field_validator("launch_url")
    @classmethod
    def public_application_address(cls, value: str) -> str:
        parts = urlsplit(value)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username
            or parts.password
            or parts.query
            or parts.fragment
            or any(c.isspace() for c in value)
        ):
            raise ValueError(
                "Use a stable HTTPS application address without credentials, query secrets or fragments."
            )
        return value


def capability_version_view(version: CapabilityVersion) -> dict[str, Any]:
    if canonical_hash(version.manifest) != version.manifest_sha256:
        raise Problem(
            409, "INPUT_INTEGRITY_ERROR", "The capability descriptor failed its integrity check."
        )
    return {
        **record(version),
        **version.manifest,
        "builtin": False,
        "availability": "configured" if version.manifest["enabled"] else "disabled",
        "execution": "external_link",
        "verification": "owner_registered; external access not verified",
    }


def publish_capability(
    db: Session, user_id: str, project_id: str, data: CapabilityCreate
) -> CapabilityVersion:
    project = project_access(db, user_id, project_id, admin=True)
    db.refresh(project, with_for_update=True)
    previous = db.scalar(
        select(CapabilityVersion)
        .where(CapabilityVersion.project_id == project.id, CapabilityVersion.key == data.key)
        .order_by(CapabilityVersion.version.desc())
        .limit(1)
    )
    manifest = data.model_dump(exclude={"previous_id"})
    digest = canonical_hash(manifest)
    if previous and previous.manifest_sha256 == digest and previous.previous_id == data.previous_id:
        return previous
    if data.previous_id != (previous.id if previous else None):
        raise conflict("Publish from the current capability descriptor version.")
    version = persist(
        db,
        CapabilityVersion(
            tenant_id=project.tenant_id,
            project_id=project.id,
            author_id=user_id,
            key=data.key,
            version=previous.version + 1 if previous else 1,
            previous_id=data.previous_id,
            manifest=manifest,
            manifest_sha256=digest,
        ),
    )
    emit(
        db,
        project,
        "capability.published",
        f"Configured capability: {data.title}",
        user_id,
        refs={"capability_id": version.id, "version": version.version, "manifest_sha256": digest},
    )
    return version


def capability_catalog(
    db: Session, user_id: str, project_id: str, config: Settings
) -> dict[str, Any]:
    project = project_access(db, user_id, project_id)
    endpoints = []
    for runner in db.scalars(
        select(Runner).where(
            Runner.project_id == project.id,
            Runner.tenant_id == project.tenant_id,
            Runner.status == "active",
        )
    ):
        try:
            project_access(db, runner.owner_id, project.id)
        except Problem:
            continue
        endpoints.append(runner)

    def capability(
        key: str,
        title: str,
        category: str,
        description: str,
        execution: str,
        adapter: str | None = None,
        experimental: bool = False,
    ) -> dict[str, Any]:
        matching = [r for r in endpoints if r.adapter == adapter]
        online = [r for r in matching if time.time() - r.last_seen <= config.runner_offline_seconds]
        availability = (
            "available" if adapter is None else "configured" if matching else "connection_required"
        )
        return {
            "id": key,
            "key": key,
            "title": title,
            "category": category,
            "provider": "MarkovStudio",
            "description": description,
            "builtin": True,
            "enabled": True,
            "version": 1,
            "execution": execution,
            "availability": availability,
            "launch_url": None,
            "verification": "experimental" if experimental else "implemented",
            "configured_endpoints": len(matching),
            "online_endpoints": len(online),
        }

    builtins = [
        capability(
            "opencode-analysis",
            "Agent analysis",
            "analysis",
            "Version-bound shared analysis by your MarkovStudio agent on its Local or server runtime.",
            "analysis_request",
            "opencode",
        ),
        capability(
            "research-experiments",
            "Computational experiments",
            "compute",
            "Fixed contracts, candidates, specs and finite campaign approvals.",
            "research_panel",
        ),
        capability(
            "numerical-runner",
            "Installed numerical adapter",
            "compute",
            "Explicitly paired owner-managed numerical computations.",
            "campaign_request",
            "science",
        ),
        capability(
            "slurm-facility",
            "Slurm facility jobs",
            "compute",
            "Approved resource plans, submission journals and observed scheduler outcomes.",
            "campaign_request",
            "slurm",
            True,
        ),
        capability(
            "research-figures",
            "Versioned figures",
            "visualization",
            "Fixed comparisons with semantic annotations and traceable exports.",
            "research_panel",
        ),
        capability(
            "shared-evidence",
            "Shared knowledge and evidence",
            "knowledge",
            "Explicit checkpoints, selected artifacts, findings and recorded decisions.",
            "evidence_panel",
        ),
    ]
    latest = (
        select(CapabilityVersion.key, func.max(CapabilityVersion.version).label("version"))
        .where(
            CapabilityVersion.project_id == project.id,
            CapabilityVersion.tenant_id == project.tenant_id,
        )
        .group_by(CapabilityVersion.key)
        .subquery()
    )
    registered = db.scalars(
        select(CapabilityVersion)
        .join(
            latest,
            (CapabilityVersion.key == latest.c.key)
            & (CapabilityVersion.version == latest.c.version),
        )
        .where(
            CapabilityVersion.project_id == project.id,
            CapabilityVersion.tenant_id == project.tenant_id,
        )
        .order_by(CapabilityVersion.key)
        .limit(100)
    )
    return {
        "project_id": project.id,
        "capabilities": builtins + [capability_version_view(v) for v in registered],
        "scope": "current project membership; discovery does not grant provider or execution authority",
    }
