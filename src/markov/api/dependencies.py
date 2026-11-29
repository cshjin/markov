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
    """Authenticate without holding a database session for the request lifetime.

    Used by long-poll endpoints: the poll loop opens its own short sessions per
    iteration, so a 25-second wait must not pin a pooled connection or the
    caller's session open the whole time.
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


def idempotency_key(value: Annotated[str | None, Header(alias="Idempotency-Key")] = None) -> str:
    if not value or not 8 <= len(value) <= 100:
        raise Problem(
            422,
            "IDEMPOTENCY_KEY_REQUIRED",
            "Supply an Idempotency-Key of 8–100 characters for this operation.",
        )
    return value


IdempotencyKey = Annotated[str, Depends(idempotency_key)]


def expected_version(value: Annotated[str | None, Header(alias="If-Match")] = None) -> int:
    if not value:
        raise Problem(428, "VERSION_REQUIRED", "Supply the current version in If-Match.")
    try:
        return int(value.strip('"'))
    except ValueError as error:
        raise Problem(422, "INVALID_VERSION", "If-Match must be a version number.") from error


Version = Annotated[int, Depends(expected_version)]
