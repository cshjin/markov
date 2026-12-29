"""Owned, loopback-only personal service supervised over private stdio by the desktop."""

import argparse
import asyncio
import contextlib
import getpass
import json
import os
import secrets
import socket
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Literal

import uvicorn
from pydantic import BaseModel, ConfigDict, StringConstraints

from markov import __version__
from markov.client import write_private_json
from markov.config import Settings
from markov.db import Database, persist
from markov.errors import Problem
from markov.migration import upgrade_database
from markov.models import (
    Credential,
    Membership,
    Project,
    ProjectMember,
    Team,
    User,
    Workspace,
    new_id,
)
from markov.security import issue_credential, password_hash

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]


class PersonalIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol: Literal["markov.personal/1"] = "markov.personal/1"
    user_id: Identifier
    tenant_id: Identifier
    project_id: Identifier
    workspace_id: Identifier


@contextlib.contextmanager
def personal_lock(root: Path) -> Iterator[None]:
    """The process holding this OS lock owns this personal database's lifetime."""
    path = root / "service.lock"
    if path.is_symlink():
        raise Problem(
            409, "INVALID_PERSONAL_STATE", "Personal state cannot use a symbolic lock file."
        )
    with path.open("a+b") as stream:
        os.chmod(path, 0o600)
        if sys.platform == "win32":
            import msvcrt

            if stream.seek(0, 2) == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise Problem(
                    409, "PERSONAL_SERVICE_IN_USE", "Another desktop owns this personal service."
                ) from error
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise Problem(
                    409, "PERSONAL_SERVICE_IN_USE", "Another desktop owns this personal service."
                ) from error
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def personal_identity(root: Path) -> PersonalIdentity:
    path = root / "identity.json"
    database = root / "personal.sqlite3"
    if path.is_symlink() or database.is_symlink():
        raise Problem(
            409, "INVALID_PERSONAL_STATE", "Personal identity and database must be ordinary files."
        )
    if path.exists():
        if path.stat().st_size > 4096:
            raise Problem(409, "INVALID_PERSONAL_STATE", "Invalid personal identity record.")
        return PersonalIdentity.model_validate_json(path.read_text(encoding="utf-8"))
    if database.exists():
        raise Problem(
            409,
            "PERSONAL_OWNER_UNKNOWN",
            "This database has no personal ownership marker. Preserve it for recovery.",
        )
    identity = PersonalIdentity(
        user_id=new_id(), tenant_id=new_id(), project_id=new_id(), workspace_id=new_id()
    )
    # Write ownership intent before DB initialization so interrupted setup can resume.
    write_private_json(path, identity.model_dump())
    return identity


def local_owner_name() -> str:
    """The signed-in OS account names the Local owner; nothing leaves this computer."""
    try:
        name = getpass.getuser().strip()
    except (ImportError, KeyError, OSError):
        # On Windows under a minimal allowlisted env (no USERNAME), Python's
        # getpass.getuser() falls back to `import pwd` and raises ModuleNotFoundError.
        try:
            name = Path.home().name.strip()
        except (OSError, RuntimeError):
            name = ""
    return name[:100] if name.isprintable() and name else "Local owner"


def initialize_personal(database: Database, identity: PersonalIdentity) -> tuple[str, str]:
    upgrade_database(database.engine)
    with database.session(write=True) as db:
        user = db.get(User, identity.user_id)
        if not user:
            user = persist(
                db,
                User(
                    id=identity.user_id,
                    email="owner@personal.markov.local",
                    handle="local-owner",
                    name=local_owner_name(),
                    password_hash=password_hash(secrets.token_urlsafe(40)),
                ),
            )
            persist(db, Team(id=identity.tenant_id, name="Local", owner_id=user.id))
            persist(db, Membership(tenant_id=identity.tenant_id, user_id=user.id, role="owner"))
            persist(
                db,
                Project(
                    id=identity.project_id,
                    tenant_id=identity.tenant_id,
                    name="Personal research",
                    description="Private local research state",
                    owner_id=user.id,
                ),
            )
            persist(
                db,
                ProjectMember(
                    tenant_id=identity.tenant_id,
                    project_id=identity.project_id,
                    user_id=user.id,
                    role="owner",
                ),
            )
            persist(
                db,
                Workspace(
                    id=identity.workspace_id,
                    tenant_id=identity.tenant_id,
                    project_id=identity.project_id,
                    owner_id=user.id,
                    title="Local research",
                    goal="Explore locally and explicitly publish the evidence needed for a handoff.",
                ),
            )
        project = db.get(Project, identity.project_id)
        team = db.get(Team, identity.tenant_id)
        workspace = db.get(Workspace, identity.workspace_id)
        if (
            not user.active
            or not project
            or not team
            or not workspace
            or project.owner_id != user.id
            or team.owner_id != user.id
            or workspace.project_id != project.id
            or project.tenant_id != team.id
        ):
            raise Problem(
                409,
                "PERSONAL_OWNER_MISMATCH",
                "The personal ownership marker does not match this database.",
            )
        token, credential = issue_credential(
            db, user.id, "api", "Owned desktop personal service", 86400
        )
        return token, credential.id


def serve_personal(data_dir: Path) -> None:
    """Emit one bounded readiness record to the owning process; EOF requests shutdown."""
    if sys.stdout.isatty():
        raise Problem(
            422,
            "PRIVATE_PIPE_REQUIRED",
            "The personal service requires a private stdout pipe owned by the desktop.",
        )
    root = data_dir.resolve()
    if root in {Path(root.anchor), Path.home().resolve()}:
        raise Problem(
            422, "INVALID_PERSONAL_DIRECTORY", "Use a dedicated personal-service directory."
        )
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    # This process has a distinct configuration. Parent model/remote-hub secrets
    # are not inputs to a personal service or its model workers.
    for key in list(os.environ):
        if key.startswith("MARKOV_"):
            os.environ.pop(key)
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    os.environ["MARKOV_DATABASE_URL"] = f"sqlite:///{root / 'personal.sqlite3'}"
    os.environ["MARKOV_DATA_DIR"] = str(root)
    from markov.main import create_app
    from markov.research_execution import expire_run_leases
    from markov.tasks import expire_leases

    with personal_lock(root):
        identity = personal_identity(root)
        database = Database(f"sqlite:///{root / 'personal.sqlite3'}")
        token, credential_id = initialize_personal(database, identity)
        os.chmod(root / "personal.sqlite3", 0o600)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        bundle_root = getattr(sys, "_MEIPASS", None)
        settings = Settings(
            _env_file=None,
            database_url=f"sqlite:///{root / 'personal.sqlite3'}",
            data_dir=root,
            app_url=url,
            allowed_origins=[url],
            allow_registration=False,
            demo_enabled=False,
            embedded_worker=False,
            model_provider="openai",
            model_name="MarkovStudio engine",
            model_base_url="http://127.0.0.1:1/v1",
            model_api_key="",
            web_dist=Path(bundle_root) / "web" / "dist" if bundle_root else None,
        )
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(settings, database, migrate=False),
                log_level="warning",
                access_log=False,
                timeout_graceful_shutdown=2,
            )
        )
        stopping = threading.Event()

        def watch_parent() -> None:
            sys.stdin.buffer.read(1)
            stopping.set()
            server.should_exit = True

        def recover() -> None:
            while not stopping.wait(2):
                with database.session(write=True) as db:
                    expire_leases(db)
                    expire_run_leases(db)

        async def run() -> None:
            task = asyncio.create_task(server.serve(sockets=[listener]))
            while not server.started and not task.done():
                await asyncio.sleep(0.01)
            if not server.started:
                await task
                raise RuntimeError("The personal service did not start.")
            print(
                json.dumps(
                    {
                        "protocol": "markov.desktop/1",
                        "version": __version__,
                        "url": url,
                        "token": token,
                        "user_id": identity.user_id,
                        "project_id": identity.project_id,
                        "workspace_id": identity.workspace_id,
                    }
                ),
                flush=True,
            )
            threading.Thread(target=watch_parent, daemon=True).start()
            await task

        recovery = threading.Thread(target=recover, daemon=True)
        recovery.start()
        try:
            asyncio.run(run())
        finally:
            stopping.set()
            recovery.join(timeout=5)
            listener.close()
            with database.session(write=True) as db:
                credential = db.get(Credential, credential_id)
                if credential:
                    credential.revoked_at = time.time()
            database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        serve_personal(args.data_dir)
    except (Problem, ValueError, OSError) as error:
        code = error.code if isinstance(error, Problem) else "PERSONAL_SERVICE_FAILED"
        print(
            json.dumps(
                {
                    "error": {
                        "code": code,
                        "message": "Unable to start the owned personal service. Inspect the selected data directory and installation.",
                    }
                }
            ),
            file=sys.stderr,
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
