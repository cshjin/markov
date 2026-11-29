"""Project skills: reusable methods that agents receive as text, never as code or authority."""

from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.models import (
    Agent,
    AgentSkill,
    ArtifactVersion,
    Project,
    Skill,
    SkillVersion,
    Task,
)
from markov.policy import agent_access, project_access, skill_access, workspace_access
from markov.reviews import latest_review
from markov.schemas import Input
from markov.security import canonical_hash, sha256
from markov.snapshots import safe_path
from markov.views import record

MAX_CONTENT = 65536
MAX_FILES = 20
MAX_TOTAL = 262144
MAX_BINDINGS = 20


def no_nul(value: str) -> str:
    # PostgreSQL text cannot hold NUL, and no method needs it.
    if "\x00" in value:
        raise ValueError("Skill text cannot contain NUL characters.")
    return value


class SkillFile(Input):
    path: str = Field(min_length=1, max_length=200)
    content: str = Field(max_length=MAX_CONTENT)

    @field_validator("path")
    @classmethod
    def relative_path(cls, value: str) -> str:
        if "\\" in value or safe_path_or_none(value) != value:
            raise ValueError(
                "Use a safe relative path: no '.', '..', drive letters, hidden credential "
                "folders or .env files."
            )
        return value

    @field_validator("content")
    @classmethod
    def text_only(cls, value: str) -> str:
        return no_nul(value)


def safe_path_or_none(path: str) -> str | None:
    try:
        return safe_path(path)
    except Problem:
        return None


class Authored(Input):
    kind: Literal["authored"] = "authored"


class Imported(Input):
    """Fetched by the client. The server records the source and checks the hash; it never fetches."""

    kind: Literal["imported"]
    source_url: str = Field(max_length=2000)
    commit: str | None = Field(default=None, pattern=r"^[0-9a-f]{7,40}$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("source_url")
    @classmethod
    def public_source(cls, value: str) -> str:
        if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("Record the address without spaces or control characters.")
        parts = urlsplit(value)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username
            or parts.password
            or parts.query
            or parts.fragment
        ):
            # Query strings often carry access tokens; the URL is shown to the whole project.
            raise ValueError(
                "Record an HTTPS address without credentials, a query string or a fragment."
            )
        return value


class FromCheckpoint(Input):
    """Published from a shared checkpoint artifact, whose content becomes SKILL.md."""

    kind: Literal["checkpoint"]
    artifact_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class FromReview(Input):
    """Saved from a person's review of a task's result, under that person's name."""

    kind: Literal["review"]
    task_id: str = Field(pattern=r"^[a-f0-9]{32}$")


Provenance = Annotated[
    Authored | Imported | FromCheckpoint | FromReview, Field(discriminator="kind")
]


class SkillContent(Input):
    content: str | None = Field(default=None, min_length=1, max_length=MAX_CONTENT)
    files: list[SkillFile] = Field(default_factory=list, max_length=MAX_FILES)
    provenance: Provenance = Field(default_factory=Authored)

    @field_validator("content")
    @classmethod
    def text_only(cls, value: str | None) -> str | None:
        return no_nul(value) if value is not None else None

    @model_validator(mode="after")
    def bounded(self) -> "SkillContent":
        paths = [file.path for file in self.files]
        if len(set(paths)) != len(paths) or "SKILL.md" in paths:
            raise ValueError("Supporting file paths must be unique and cannot be SKILL.md.")
        if self.provenance.kind == "checkpoint":
            if self.content is not None:
                raise ValueError("A checkpoint skill takes its text from the artifact.")
        elif self.content is None:
            raise ValueError("Provide the SKILL.md text.")
        size = len(self.content or "") + sum(len(file.content) for file in self.files)
        if size > MAX_TOTAL:
            raise ValueError(f"A skill version holds at most {MAX_TOTAL} characters.")
        return self


class SkillCreate(SkillContent):
    handle: str = Field(pattern=r"^[a-z][a-z0-9-]{1,39}$")
    title: str = Field(min_length=1, max_length=180)
    description: str = Field(default="", max_length=2000)

    @field_validator("title")
    @classmethod
    def plain_title(cls, value: str) -> str:
        value = no_nul(value).strip()
        if not value:
            raise ValueError("Give the skill a title.")
        return value

    @field_validator("description")
    @classmethod
    def plain_description(cls, value: str) -> str:
        return no_nul(value).strip()


class SkillVersionCreate(SkillContent):
    supersedes_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class SkillBinding(Input):
    skill_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    version_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    required: bool = False


class AgentSkillsUpdate(Input):
    bindings: list[SkillBinding] = Field(default_factory=list, max_length=MAX_BINDINGS)

    @model_validator(mode="after")
    def distinct(self) -> "AgentSkillsUpdate":
        ids = [binding.skill_id for binding in self.bindings]
        if len(set(ids)) != len(ids):
            raise ValueError("Bind each skill at most once.")
        return self


def files_view(files: list[SkillFile] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries = [file.model_dump() if isinstance(file, SkillFile) else file for file in files]
    return [
        {
            "path": f["path"],
            "content": f["content"],
            "sha256": sha256(f["content"]),
            "size": len(f["content"]),
        }
        for f in sorted(entries, key=lambda f: f["path"])
    ]


def body_digest(content: str, files: list[dict[str, Any]], provenance: dict[str, Any]) -> str:
    """What a version says and where it came from, without its place in the history."""
    return canonical_hash(
        {
            "content": content,
            "files": [{"path": f["path"], "sha256": sha256(f["content"])} for f in files],
            "provenance": provenance,
        }
    )


def version_digest(
    skill_id: str,
    sequence: int,
    supersedes_id: str | None,
    author_id: str,
    content: str,
    files: list[dict[str, Any]],
    provenance: dict[str, Any],
) -> str:
    """The whole publication: text, files, provenance, author and place in the history."""
    return canonical_hash(
        {
            "skill_id": skill_id,
            "sequence": sequence,
            "supersedes_id": supersedes_id,
            "author_id": author_id,
            "body": body_digest(content, files, provenance),
        }
    )


def verified(version: SkillVersion) -> SkillVersion:
    try:
        digest = version_digest(
            version.skill_id,
            version.sequence,
            version.supersedes_id,
            version.author_id,
            version.content,
            version.files,
            version.provenance,
        )
        files_intact = all(
            f.get("sha256") == sha256(f["content"]) and f.get("size") == len(f["content"])
            for f in version.files
        )
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        digest, files_intact = None, False
    if digest != version.sha256 or not files_intact:
        raise Problem(409, "INPUT_INTEGRITY_ERROR", "The skill version failed its integrity check.")
    return version


def trust(provenance: dict[str, Any]) -> str:
    # Imported text is somebody else's words; delivery is not evidence that it is followed.
    return "untrusted_text" if provenance["kind"] == "imported" else "authored"


def version_view(version: SkillVersion, *, content: bool = True) -> dict[str, Any]:
    """Text is verified whenever it is returned; history rows carry metadata only."""
    if content:
        verified(version)
    view = record(version, exclude=set() if content else {"content", "files"})
    if not content:
        view["files"] = [{"path": f["path"], "sha256": f["sha256"]} for f in version.files]
    view["trust"] = trust(version.provenance)
    return view


def latest_version(db: Session, skill_id: str) -> SkillVersion | None:
    return db.scalar(
        select(SkillVersion)
        .where(SkillVersion.skill_id == skill_id)
        .order_by(SkillVersion.sequence.desc())
        .limit(1)
    )


def skill_view(db: Session, skill: Skill, *, versions: bool = False) -> dict[str, Any]:
    latest = latest_version(db, skill.id)
    view = {
        **record(skill),
        "latest": version_view(latest, content=versions) if latest else None,
    }
    if versions:
        view["versions"] = [
            version_view(v, content=False)
            for v in db.scalars(
                select(SkillVersion)
                .where(SkillVersion.skill_id == skill.id)
                .order_by(SkillVersion.sequence.desc())
            )
        ]
    return view


def project_skills(db: Session, user_id: str, project_id: str) -> list[dict[str, Any]]:
    project = project_access(db, user_id, project_id)
    skills = db.scalars(
        select(Skill)
        .where(Skill.project_id == project.id, Skill.tenant_id == project.tenant_id)
        .order_by(Skill.handle)
        .limit(500)
    )
    return [skill_view(db, skill) for skill in skills]


def resolve_content(
    db: Session, user_id: str, project: Project, data: SkillContent
) -> tuple[str, dict[str, Any]]:
    provenance = data.provenance.model_dump()
    if isinstance(data.provenance, FromCheckpoint):
        artifact = db.get(ArtifactVersion, data.provenance.artifact_id)
        if not artifact or artifact.project_id != project.id or not artifact.checkpoint_id:
            raise not_found()
        workspace_access(db, user_id, artifact.workspace_id)
        if sha256(artifact.content) != artifact.sha256:
            raise Problem(
                409, "INPUT_INTEGRITY_ERROR", "The artifact failed its content integrity check."
            )
        if not artifact.content.strip():
            raise Problem(422, "INVALID_SKILL", "This artifact is empty.")
        if len(artifact.content) > MAX_CONTENT:
            raise Problem(422, "INVALID_SKILL", "This artifact is too large for a skill.")
        provenance.update(
            path=artifact.path,
            sha256=artifact.sha256,
            checkpoint_id=artifact.checkpoint_id,
            workspace_id=artifact.workspace_id,
        )
        return artifact.content, provenance
    assert data.content is not None
    if isinstance(data.provenance, Imported) and sha256(data.content) != data.provenance.sha256:
        raise Problem(422, "INVALID_SKILL", "The imported text does not match its recorded hash.")
    if isinstance(data.provenance, FromReview):
        task = db.get(Task, data.provenance.task_id)
        if not task or task.project_id != project.id:
            raise not_found()
        workspace_access(db, user_id, task.workspace_id)
        review = latest_review(db, task)
        if not review:
            raise Problem(422, "INVALID_SKILL", "Save a skill from a task after it is reviewed.")
        if review["reviewed_by"] != user_id:
            raise Problem(
                403, "FORBIDDEN", "Only the person who recorded the review can save it as a skill."
            )
        # The exact review this method came from, not the task's later state.
        provenance.update(
            review_id=review["id"],
            review_status=review.get("review_status", task.review_status),
            reviewed_by=user_id,
            task_version=review.get("task_version"),
            note_sha256=sha256(review.get("note") or ""),
            workspace_id=task.workspace_id,
        )
    return data.content, provenance


def add_version(
    db: Session,
    user_id: str,
    project: Project,
    skill: Skill,
    data: SkillContent,
    previous: SkillVersion | None,
    content: str,
    provenance: dict[str, Any],
) -> SkillVersion:
    """A new version from content and provenance already resolved by `resolve_content`."""
    files = files_view(data.files)
    size = len(content) + sum(f["size"] for f in files)
    if size > MAX_TOTAL:
        raise Problem(
            422, "INVALID_SKILL", f"A skill version holds at most {MAX_TOTAL} characters."
        )
    sequence = previous.sequence + 1 if previous else 1
    supersedes_id = previous.id if previous else None
    return persist(
        db,
        SkillVersion(
            tenant_id=project.tenant_id,
            project_id=project.id,
            skill_id=skill.id,
            sequence=sequence,
            author_id=user_id,
            supersedes_id=supersedes_id,
            content=content,
            files=files,
            provenance=provenance,
            sha256=version_digest(
                skill.id, sequence, supersedes_id, user_id, content, files, provenance
            ),
            size=size,
        ),
    )


def same_body(version: SkillVersion, content: str, data: SkillContent, provenance: dict) -> bool:
    return body_digest(version.content, version.files, version.provenance) == body_digest(
        content, files_view(data.files), provenance
    )


def create_skill(db: Session, user_id: str, project_id: str, data: SkillCreate) -> Skill:
    project = project_access(db, user_id, project_id)
    db.refresh(project, with_for_update=True)
    existing = db.scalar(
        select(Skill).where(Skill.project_id == project.id, Skill.handle == data.handle)
    )
    if existing:
        # An exact retry of the creation returns the skill it created.
        first = latest_version(db, existing.id)
        if (
            first
            and first.sequence == 1
            and existing.owner_id == user_id
            and (existing.title, existing.description) == (data.title, data.description)
        ):
            content, provenance = resolve_content(db, user_id, project, data)
            if same_body(first, content, data, provenance):
                return existing
        raise conflict("A skill with this handle already exists in the project.")
    content, provenance = resolve_content(db, user_id, project, data)
    skill = persist(
        db,
        Skill(
            tenant_id=project.tenant_id,
            project_id=project.id,
            owner_id=user_id,
            handle=data.handle,
            title=data.title,
            description=data.description,
        ),
    )
    version = add_version(db, user_id, project, skill, data, None, content, provenance)
    emit(
        db,
        project,
        "skill.published",
        f"Published skill {skill.handle} v1",
        user_id,
        refs={"skill_id": skill.id, "version_id": version.id, "sequence": 1},
    )
    return skill


def publish_version(
    db: Session, user_id: str, skill_id: str, data: SkillVersionCreate
) -> SkillVersion:
    skill = skill_access(db, user_id, skill_id, publish=True)
    db.refresh(skill, with_for_update=True)
    project = db.get(Project, skill.project_id)
    assert project is not None
    previous = latest_version(db, skill.id)
    assert previous is not None
    content, provenance = resolve_content(db, user_id, project, data)
    if previous.id != data.supersedes_id:
        # A retry of the publication that produced the latest version returns it unchanged.
        if (
            previous.supersedes_id == data.supersedes_id
            and previous.author_id == user_id
            and same_body(previous, content, data, provenance)
        ):
            return previous
        raise conflict("Publish from the latest skill version.")
    if same_body(previous, content, data, provenance):
        # Nothing changed: the latest version already says this.
        return previous
    version = add_version(db, user_id, project, skill, data, previous, content, provenance)
    emit(
        db,
        project,
        "skill.published",
        f"Published skill {skill.handle} v{version.sequence}",
        user_id,
        refs={"skill_id": skill.id, "version_id": version.id, "sequence": version.sequence},
    )
    return version


def binding_view(db: Session, binding: AgentSkill) -> dict[str, Any]:
    skill = db.get(Skill, binding.skill_id)
    assert skill is not None
    pinned = db.get(SkillVersion, binding.version_id) if binding.version_id else None
    return {
        "skill_id": skill.id,
        "handle": skill.handle,
        "title": skill.title,
        "version_id": binding.version_id,
        "sequence": pinned.sequence if pinned else None,
        "tracks_latest": pinned is None,
        "required": binding.required,
    }


def agent_skills(db: Session, agent: Agent) -> list[dict[str, Any]]:
    return [
        binding_view(db, binding)
        for binding in db.scalars(
            select(AgentSkill)
            .where(AgentSkill.agent_id == agent.id)
            .order_by(AgentSkill.created_at, AgentSkill.id)
        )
    ]


def set_agent_skills(
    db: Session, user_id: str, agent_id: str, data: AgentSkillsUpdate
) -> list[dict[str, Any]]:
    agent = agent_access(db, user_id, agent_id, owner=True)
    db.refresh(agent, with_for_update=True)
    wanted: dict[str, SkillBinding] = {}
    for binding in data.bindings:
        skill = skill_access(db, user_id, binding.skill_id)
        if skill.project_id != agent.project_id:
            raise not_found()
        if binding.version_id:
            version = db.get(SkillVersion, binding.version_id)
            if not version or version.skill_id != skill.id:
                raise not_found()
        wanted[skill.id] = binding
    current = {
        b.skill_id: b for b in db.scalars(select(AgentSkill).where(AgentSkill.agent_id == agent.id))
    }
    for skill_id, stale in current.items():
        if skill_id not in wanted:
            db.delete(stale)
    for skill_id, wish in wanted.items():
        row = current.get(skill_id)
        if row:
            row.version_id = wish.version_id
            row.required = wish.required
            row.bound_by = user_id
        else:
            persist(
                db,
                AgentSkill(
                    tenant_id=agent.tenant_id,
                    project_id=agent.project_id,
                    agent_id=agent.id,
                    skill_id=skill_id,
                    version_id=wish.version_id,
                    required=wish.required,
                    bound_by=user_id,
                ),
            )
    db.flush()
    project = db.get(Project, agent.project_id)
    assert project is not None
    emit(
        db,
        project,
        "agent.skills_bound",
        f"Updated the skills bound to @{agent.handle}",
        user_id,
        refs={"agent_id": agent.id, "skill_ids": sorted(wanted)},
    )
    return agent_skills(db, agent)


def frozen_entry(
    skill: Skill, version: SkillVersion, binding: str, *, pinned: bool, required: bool
) -> dict[str, Any]:
    return {
        "skill_id": skill.id,
        "handle": skill.handle,
        "title": skill.title,
        "version_id": version.id,
        "sequence": version.sequence,
        "sha256": version.sha256,
        "size": version.size,
        "provenance": version.provenance,
        "binding": binding,
        "pinned": pinned,
        "required": required,
    }


def freeze_skills(
    db: Session, requester_id: str, agent: Agent, skill_ids: list[str]
) -> list[dict[str, Any]]:
    """Resolve the agent's bindings and the request's skills to exact versions, once."""
    frozen: dict[str, dict[str, Any]] = {}
    for binding in db.scalars(
        select(AgentSkill)
        .where(AgentSkill.agent_id == agent.id)
        .order_by(AgentSkill.created_at, AgentSkill.id)
    ):
        skill = db.get(Skill, binding.skill_id)
        version = (
            db.get(SkillVersion, binding.version_id)
            if binding.version_id
            else latest_version(db, binding.skill_id)
        )
        if not skill or not version or skill.project_id != agent.project_id:
            raise Problem(409, "INPUT_INTEGRITY_ERROR", "A bound skill version is missing.")
        frozen[skill.id] = frozen_entry(
            verified_skill(skill, version),
            version,
            "agent",
            pinned=binding.version_id is not None,
            required=binding.required,
        )
    for skill_id in dict.fromkeys(skill_ids):
        skill = skill_access(db, requester_id, skill_id)
        if skill.project_id != agent.project_id:
            raise not_found()
        if skill.id in frozen:
            continue
        version = latest_version(db, skill.id)
        assert version is not None
        frozen[skill.id] = frozen_entry(
            verified_skill(skill, version), version, "request", pinned=False, required=False
        )
    return list(frozen.values())


def verified_skill(skill: Skill, version: SkillVersion) -> Skill:
    verified(version)
    if version.skill_id != skill.id:
        raise Problem(409, "INPUT_INTEGRITY_ERROR", "A skill version belongs to another skill.")
    return skill


def skill_package(db: Session, task: Task) -> list[dict[str, Any]]:
    """The frozen skill texts for a task's context, checked against the manifest."""
    package = []
    for entry in task.manifest.get("skills", []):
        version = db.get(SkillVersion, entry["version_id"])
        if (
            not version
            or version.skill_id != entry["skill_id"]
            or version.project_id != task.project_id
            or version.tenant_id != task.tenant_id
            or version.sha256 != entry["sha256"]
        ):
            raise Problem(
                409, "INPUT_INTEGRITY_ERROR", "A frozen skill version is missing or changed."
            )
        verified(version)
        package.append(
            {
                "handle": entry["handle"],
                "title": entry["title"],
                "sequence": entry["sequence"],
                "sha256": entry["sha256"],
                "required": entry["required"],
                "trust": trust(version.provenance),
                "content": version.content,
                "files": [{"path": f["path"], "content": f["content"]} for f in version.files],
            }
        )
    return package


def exported_versions(
    db: Session, manifests: list[dict[str, Any]], project_id: str, tenant_id: str
) -> list[dict[str, Any]]:
    """The skill versions an exploration's tasks froze, and nothing else in the project."""
    ids = sorted({s["version_id"] for m in manifests for s in m.get("skills", [])})
    if not ids:
        return []
    return [
        version_view(v)
        for v in db.scalars(
            select(SkillVersion)
            .where(
                SkillVersion.id.in_(ids),
                SkillVersion.project_id == project_id,
                SkillVersion.tenant_id == tenant_id,
            )
            .order_by(SkillVersion.skill_id, SkillVersion.sequence)
        )
    ]
