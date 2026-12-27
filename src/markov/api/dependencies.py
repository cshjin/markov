from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Header, Request
from sqlalchemy.orm import Session

from markov.config import Settings
from markov.errors import Problem
from markov.models import Runner, User
from markov.policy import active_runner
from markov.security import Principal, authenticate


def settings(request: Request) -> Settings:
    return request.app.state.settings


def session(request: Request) -> Iterator[Session]:
    with request.app.state.database.session(
        write=request.method not in {"GET", "HEAD", "OPTIONS"}
    ) as db:
        yield db


DB = Annotated[Session, Depends(session, scope="function")]
Config = Annotated[Settings, Depends(settings)]


def brief_principal(request: Request) -> Principal:
    """Authenticate with a brief, read-only session instead of one held for the request.

    Used by long-poll endpoints and by endpoints that wait for a model: neither may
    pin a pooled connection, or SQLite's writer lock, while it waits.
    """
    with request.app.state.database.session() as db:
        return authenticate(db, request_token(request))


BriefAuth = Annotated[Principal, Depends(brief_principal)]


def request_token(request: Request) -> str | None:
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return request.cookies.get("markov_session")


def principal(request: Request, db: DB) -> Principal:
    return authenticate(db, request_token(request))


def user(auth: Annotated[Principal, Depends(principal)]) -> User:
    return auth.user


Human = Annotated[User, Depends(user)]
Auth = Annotated[Principal, Depends(principal)]


def runner(request: Request, db: DB) -> Runner:
    auth = authenticate(db, request_token(request), runner=True)
    return active_runner(db, auth.user.id, auth.credential.runner_id or "")


Endpoint = Annotated[Runner, Depends(runner)]


def stop_ack_runner(request: Request, db: DB) -> Runner:
    """Narrowly allow a non-revoked runner on a paused agent to acknowledge a requested stop."""
    auth = authenticate(db, request_token(request), runner=True)
    return active_runner(db, auth.user.id, auth.credential.runner_id or "", allow_paused=True)


StopAckEndpoint = Annotated[Runner, Depends(stop_ack_runner)]


def session_bridge_principal(request: Request, db: DB) -> tuple[User, Runner | None]:
    """Allow either the agent owner's human credential or a bound active runner credential."""
    token = request_token(request)
    try:
        auth = authenticate(db, token, runner=False)
        return auth.user, None
    except Problem as exc:
        if exc.status != 403:
            raise
    auth = authenticate(db, token, runner=True)
    bound = active_runner(db, auth.user.id, auth.credential.runner_id or "")
    return auth.user, bound


SessionBridgeAuth = Annotated[tuple[User, Runner | None], Depends(session_bridge_principal)]


def client_source(request: Request) -> str:
    raw = (request.headers.get("x-markov-client") or "api").strip().casefold()
    return raw if raw in {"web", "cli", "mcp", "opencode"} else "api"


def idempotency_key(
    value: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=100)],
) -> str:
    lowered = value.casefold()
    if lowered.startswith("standing:"):
        raise Problem(
            422,
            "RESERVED_IDEMPOTENCY_KEY",
            "Idempotency keys starting with 'standing:' are reserved for standing requests.",
        )
    if lowered.startswith("slack:"):
        raise Problem(
            422,
            "RESERVED_IDEMPOTENCY_KEY",
            "Idempotency keys starting with 'slack:' are reserved for Slack deliveries.",
        )
    return value


IdempotencyKey = Annotated[str, Depends(idempotency_key)]


def optional_idempotency_key(
    value: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not 8 <= len(cleaned) <= 100:
        raise Problem(
            422,
            "INVALID_IDEMPOTENCY_KEY",
            "Supply an Idempotency-Key of 8–100 characters.",
        )
    return cleaned


OptionalIdempotencyKey = Annotated[str | None, Depends(optional_idempotency_key)]


def expected_version(value: Annotated[str | None, Header(alias="If-Match")] = None) -> int:
    if not value:
        raise Problem(428, "VERSION_REQUIRED", "Supply the current version in If-Match.")
    try:
        return int(value.strip('"'))
    except ValueError as error:
        raise Problem(422, "INVALID_VERSION", "If-Match must be a version number.") from error


Version = Annotated[int, Depends(expected_version)]
