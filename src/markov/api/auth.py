import secrets
import time

from fastapi import APIRouter, Request, Response
from sqlalchemy import func, select

from markov import __version__
from markov.api.dependencies import DB, Auth, Config, Human
from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.models import Credential, DeviceCode, Membership, Team, User
from markov.schemas import (
    DemoLogin,
    DeviceApprove,
    DevicePoll,
    DeviceStart,
    Login,
    Register,
    TokenCreate,
)
from markov.security import issue_credential, password_hash, sha256, verify_password
from markov.views import record, user_view

router = APIRouter(prefix="/v1", tags=["identity"])


def set_session(response: Response, token: str, config: Config) -> None:
    response.set_cookie(
        "markov_session",
        token,
        max_age=config.session_hours * 3600,
        httponly=True,
        secure=config.cookie_secure,
        samesite="lax",
        path="/",
    )


@router.get("/config")
def public_config(config: Config) -> dict:
    return {
        "demo_enabled": config.demo_enabled,
        "allow_registration": config.allow_registration,
        "version": __version__,
        "model_name": config.model_name,
        "model_provider": config.model_provider,
        "model_profiles": config.public_model_profiles(),
    }


@router.post("/auth/register", status_code=201)
def register(data: Register, db: DB, config: Config, request: Request, response: Response) -> dict:
    request.app.state.limiter.check(
        f"register:{request.client.host if request.client else 'local'}", 10
    )
    if not config.allow_registration and db.scalar(select(func.count()).select_from(User)):
        raise Problem(403, "REGISTRATION_DISABLED", "Registration is disabled on this instance.")
    email = str(data.email).lower()
    if db.scalar(select(User.id).where((User.email == email) | (User.handle == data.handle))):
        raise conflict("This email or handle is already registered.")
    user = persist(
        db,
        User(
            email=email,
            handle=data.handle,
            name=data.name,
            password_hash=password_hash(data.password),
        ),
    )
    team = persist(db, Team(name=data.team_name, owner_id=user.id))
    persist(db, Membership(tenant_id=team.id, user_id=user.id, role="owner"))
    token, _ = issue_credential(db, user.id, "session", "Browser", config.session_hours * 3600)
    set_session(response, token, config)
    return {"user": user_view(user)}


@router.post("/auth/login")
def login(data: Login, db: DB, config: Config, request: Request, response: Response) -> dict:
    request.app.state.limiter.check(f"login:{request.client.host if request.client else 'local'}")
    user = db.scalar(select(User).where(User.email == data.email.lower().strip()))
    valid = verify_password(data.password, user.password_hash if user else None)
    if not valid or not user or not user.active:
        raise Problem(401, "INVALID_CREDENTIALS", "The email or password is incorrect.")
    token, _ = issue_credential(db, user.id, "session", "Browser", config.session_hours * 3600)
    set_session(response, token, config)
    return {"user": user_view(user)}


@router.post("/auth/demo")
def demo_login(data: DemoLogin, db: DB, config: Config, response: Response) -> dict:
    if not config.demo_enabled:
        raise not_found()
    user = db.scalar(select(User).where(User.email == f"{data.persona}@demo.markov.local"))
    if not user:
        raise Problem(
            409,
            "DEMO_NOT_SEEDED",
            "Run `uv run markov seed --demo` to create the example workspace.",
        )
    token, _ = issue_credential(db, user.id, "session", "Demo browser", config.session_hours * 3600)
    set_session(response, token, config)
    return {"user": user_view(user)}


@router.post("/auth/logout")
def logout(auth: Auth, response: Response) -> dict:
    auth.credential.revoked_at = time.time()
    response.delete_cookie("markov_session", path="/")
    return {"ok": True}


@router.get("/me")
def me(user: Human, db: DB, config: Config) -> dict:
    teams = list(
        db.scalars(
            select(Team)
            .join(Membership, Membership.tenant_id == Team.id)
            .where(Membership.user_id == user.id, Membership.active.is_(True))
        )
    )
    return {
        "user": user_view(user),
        "teams": [record(team) for team in teams],
        "model": {
            "provider": config.model_provider,
            "name": config.model_name,
            "max_tokens": config.model_max_tokens,
            "profiles": config.public_model_profiles(),
        },
        "limits": {
            "max_file_bytes": config.max_file_bytes,
            "max_checkpoint_bytes": config.max_checkpoint_bytes,
        },
    }


@router.get("/auth/tokens")
def tokens(user: Human, db: DB) -> list[dict]:
    return [
        record(c, exclude={"token_hash"})
        for c in db.scalars(
            select(Credential)
            .where(
                Credential.user_id == user.id,
                Credential.kind == "api",
                Credential.revoked_at.is_(None),
            )
            .order_by(Credential.created_at.desc())
        )
    ]


@router.post("/auth/tokens", status_code=201)
def create_token(data: TokenCreate, user: Human, db: DB) -> dict:
    token, credential = issue_credential(db, user.id, "api", data.name, data.days * 86400)
    return {"token": token, "credential": record(credential, exclude={"token_hash"})}


@router.delete("/auth/tokens/{credential_id}")
def revoke_token(credential_id: str, user: Human, db: DB) -> dict:
    credential = db.get(Credential, credential_id)
    if not credential or credential.user_id != user.id:
        raise not_found()
    credential.revoked_at = time.time()
    return {"ok": True}


@router.post("/auth/device/start")
def start_device(data: DeviceStart, db: DB, config: Config, request: Request) -> dict:
    request.app.state.limiter.check(
        f"device:{request.client.host if request.client else 'local'}", 10
    )
    device_code = secrets.token_urlsafe(32)
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    user_code = "".join(secrets.choice(alphabet) for _ in range(8))
    persist(
        db,
        DeviceCode(
            device_hash=sha256(device_code),
            user_code=user_code,
            name=data.name,
            expires_at=time.time() + 600,
        ),
    )
    return {
        "device_code": device_code,
        "user_code": user_code,
        "verification_uri": f"{config.app_url.rstrip('/')}/connect",
        "expires_in": 600,
        "interval": 5,
    }


@router.get("/auth/device/{user_code}")
def describe_device(user_code: str, user: Human, db: DB, request: Request) -> dict:
    request.app.state.limiter.check(f"device_lookup:{user.id}", 15)
    device = db.scalar(
        select(DeviceCode).where(DeviceCode.user_code == user_code.replace("-", "").upper())
    )
    if not device or device.expires_at <= time.time() or device.consumed or device.user_id:
        raise not_found()
    return {"name": device.name, "expires_at": device.expires_at, "user_code": device.user_code}


@router.post("/auth/device/approve")
def approve_device(data: DeviceApprove, user: Human, db: DB, request: Request) -> dict:
    request.app.state.limiter.check(f"device_approve:{user.id}", 15)
    device = db.scalar(
        select(DeviceCode)
        .where(DeviceCode.user_code == data.user_code.replace("-", "").upper())
        .with_for_update()
    )
    if not device or device.expires_at <= time.time() or device.consumed or device.user_id:
        raise not_found()
    device.user_id = user.id
    return {"ok": True}


@router.post("/auth/device/token")
def poll_device(data: DevicePoll, db: DB) -> dict:
    device = db.scalar(
        select(DeviceCode)
        .where(DeviceCode.device_hash == sha256(data.device_code))
        .with_for_update()
    )
    if not device or device.expires_at <= time.time() or device.consumed:
        raise Problem(400, "EXPIRED_DEVICE_CODE", "Start a new device authorization.")
    if device.last_poll + 4 > time.time():
        return {"status": "slow_down", "interval": 5}
    device.last_poll = time.time()
    if not device.user_id:
        return {"status": "authorization_pending", "interval": 5}
    device.consumed = True
    token, credential = issue_credential(
        db, device.user_id, "api", device.name, 30 * 86400, device_login=True
    )
    return {"status": "approved", "token": token, "expires_at": credential.expires_at}
