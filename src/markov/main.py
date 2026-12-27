import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from starlette.middleware.base import RequestResponseEndpoint
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import Response

from markov import __version__
from markov.api import (
    agents,
    auth,
    brief,
    campaigns,
    capabilities,
    comments,
    event_feed,
    facility_jobs,
    figures,
    fleets,
    pairings,
    projects,
    promotions,
    research,
    research_execution,
    research_links,
    research_runs,
    skills,
    slack,
    standing,
    work,
    workspaces,
)
from markov.config import Settings, get_settings
from markov.db import Database
from markov.errors import Problem
from markov.middleware import BodyLimitMiddleware
from markov.migration import upgrade_database
from markov.models import new_id
from markov.security import RateLimiter
from markov.slack import SlackNotifier
from markov.standing import StandingEvaluator
from markov.worker import HostedWorker

logger = logging.getLogger("markov.api")
WEB_DIST = Path(__file__).resolve().parents[2] / "web" / "dist"


def create_app(
    settings: Settings | None = None, database: Database | None = None, *, migrate: bool = True
) -> FastAPI:
    config = settings or get_settings()
    storage = database or Database(config.database_url)
    web_dist = (config.web_dist or WEB_DIST).resolve()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if migrate:
            upgrade_database(storage.engine)
        worker_task = (
            asyncio.create_task(HostedWorker(storage, config).run())
            if config.embedded_worker
            else None
        )
        evaluator = StandingEvaluator(storage, config) if config.standing_evaluator else None
        evaluator_task = asyncio.create_task(evaluator.run()) if evaluator else None
        slack_notifier = (
            SlackNotifier(storage, config)
            if config.slack_bot_token and config.embedded_worker
            else None
        )
        slack_notifier_task = asyncio.create_task(slack_notifier.run()) if slack_notifier else None
        try:
            yield
        finally:
            slack_idle = True
            if slack_notifier and slack_notifier_task:
                slack_notifier.stop()
                slack_notifier_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await slack_notifier_task
                slack_idle = await asyncio.to_thread(slack_notifier.wait_idle, 5.0)
            evaluator_idle = True
            if evaluator and evaluator_task:
                evaluator.stop()
                try:
                    # Wait cooperatively long enough for an in-flight DB step / SQLite busy wait
                    # to finish cleanly before disposing the engine; idle waits wake immediately.
                    await asyncio.wait_for(evaluator_task, timeout=35.0)
                except (TimeoutError, asyncio.CancelledError):
                    evaluator_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await evaluator_task
                evaluator_idle = await asyncio.to_thread(evaluator.wait_idle, 5.0)
                if not evaluator_idle:
                    logger.warning(
                        "Standing request evaluator thread still active at shutdown; "
                        "skipping premature database disposal."
                    )
            if worker_task:
                worker_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await worker_task
            if database is None and evaluator_idle and slack_idle:
                await asyncio.to_thread(storage.close)

    app = FastAPI(
        title="MarkovStudio Collaboration and Research API",
        version=__version__,
        description="Version-bound shared work for people and their independent agents.",
        lifespan=lifespan,
        docs_url="/v1/docs",
        openapi_url="/v1/openapi.json",
        redoc_url=None,
    )
    app.state.settings = config
    app.state.database = storage
    app.state.limiter = RateLimiter()

    @app.exception_handler(Problem)
    async def problem_handler(request: Request, error: Problem) -> JSONResponse:
        return JSONResponse(
            status_code=error.status,
            content={
                "error": {
                    "code": error.code,
                    "message": error.message,
                    "request_id": getattr(request.state, "request_id", None),
                }
            },
        )

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, error: RequestValidationError) -> JSONResponse:
        # Pydantic's raw error objects include input values; credentials and source
        # text must not be echoed into error telemetry or validation responses.
        fields = [
            ".".join(str(part) for part in item["loc"]) + ": " + item["msg"]
            for item in error.errors()[:8]
        ]
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "; ".join(fields),
                    "request_id": getattr(request.state, "request_id", None),
                }
            },
        )

    @app.exception_handler(IntegrityError)
    async def integrity_handler(request: Request, _: IntegrityError) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={
                "error": {
                    "code": "CONFLICT",
                    "message": "A conflicting update already exists. Refresh and try again.",
                    "request_id": getattr(request.state, "request_id", None),
                }
            },
        )

    @app.middleware("http")
    async def request_boundary(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = new_id()
        request.state.request_id = request_id
        started = time.monotonic()
        if request.method in {"POST", "PATCH", "PUT", "DELETE"} and request.url.path.startswith(
            "/v1"
        ):
            origin = request.headers.get("origin")
            if origin and origin not in config.allowed_origins:
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": {
                            "code": "ORIGIN_NOT_ALLOWED",
                            "message": "This browser origin is not allowed.",
                            "request_id": request_id,
                        }
                    },
                )
            if (
                request.cookies.get("markov_session")
                and not request.headers.get("authorization")
                and request.headers.get("x-markov-client") != "web"
            ):
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": {
                            "code": "CSRF_CHECK_FAILED",
                            "message": "A same-origin Markov client header is required.",
                            "request_id": request_id,
                        }
                    },
                )
            try:
                if (
                    int(request.headers.get("content-length", "0"))
                    > config.max_checkpoint_bytes * 3
                ):
                    return JSONResponse(
                        status_code=413,
                        content={
                            "error": {
                                "code": "BODY_TOO_LARGE",
                                "message": "Request body exceeds the instance limit.",
                                "request_id": request_id,
                            }
                        },
                    )
            except ValueError:
                return JSONResponse(
                    status_code=400,
                    content={
                        "error": {
                            "code": "INVALID_REQUEST",
                            "message": "Invalid Content-Length.",
                            "request_id": request_id,
                        }
                    },
                )
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.url.path.startswith("/v1"):
            response.headers["Cache-Control"] = "no-store"
        if not request.url.path.startswith("/v1/docs"):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
            )
        if response.status_code >= 500:
            logger.error(
                "request_id=%s method=%s path=%s status=%s duration_ms=%.0f",
                request_id,
                request.method,
                request.url.path,
                response.status_code,
                (time.monotonic() - started) * 1000,
            )
        return response

    hosts = {urlsplit(origin).hostname for origin in config.allowed_origins} | {
        urlsplit(config.app_url).hostname,
        "testserver",
    }
    app.add_middleware(BodyLimitMiddleware, max_bytes=config.max_checkpoint_bytes * 3)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[host for host in hosts if host])
    app.add_middleware(GZipMiddleware, minimum_size=1000)
    for router in [
        auth.router,
        projects.router,
        workspaces.router,
        comments.router,
        brief.router,
        agents.router,
        fleets.router,
        work.router,
        pairings.router,
        research.router,
        research_runs.router,
        campaigns.router,
        figures.router,
        research_links.router,
        research_execution.router,
        facility_jobs.router,
        event_feed.router,
        capabilities.router,
        skills.router,
        slack.router,
        standing.router,
        promotions.router,
    ]:
        app.include_router(router)

    @app.get("/healthz", tags=["operations"])
    def health() -> dict:
        with storage.session() as db:
            db.execute(text("SELECT 1"))
        return {"status": "ok", "version": __version__}

    @app.get("/{path:path}", include_in_schema=False, response_model=None)
    def web(path: str) -> FileResponse | JSONResponse:
        if path.startswith("v1/"):
            return JSONResponse(
                status_code=404,
                content={"error": {"code": "NOT_FOUND", "message": "Unknown API endpoint."}},
            )
        candidate = (web_dist / path).resolve()
        if candidate.is_relative_to(web_dist) and candidate.is_file():
            return FileResponse(candidate)
        index = web_dist / "index.html"
        if index.is_file():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return JSONResponse(
            status_code=503,
            content={
                "message": "Build the web app with `npm --prefix web ci` and `npm --prefix web run build`, then refresh.",
                "api_docs": "/v1/docs",
            },
        )

    return app


app = create_app()
