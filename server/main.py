"""FastAPI application factory.

Run with uvicorn server.main:create_app --factory, or simply python -m server.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from server import __version__
from server.api import router as api_router
from server.config import Settings
from server.db import create_engine, create_schema, dispose
from server.errors import ScratchpadError
from server.hub import RoomHub
from server.logging_setup import configure_logging, get_logger
from server.repository import Repository
from server.validation import token_matches
from server.ws import router as ws_router


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or Settings.from_env()
    configure_logging(resolved.log_level, resolved.log_format)
    logger = get_logger("app")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = create_engine(resolved)
        await create_schema(engine)
        repository = Repository(engine, max_snapshot_bytes=resolved.max_snapshot_bytes)
        hub = RoomHub(repository, resolved)
        app.state.settings = resolved
        app.state.engine = engine
        app.state.repository = repository
        app.state.hub = hub
        logger.info(
            "server.started",
            extra={"database": resolved.database_display, "port": resolved.port},
        )
        try:
            yield
        finally:
            await hub.shutdown()
            await dispose(engine)
            logger.info("server.stopped")

    app = FastAPI(
        title="CRDT LaTeX Scratchpad",
        version=__version__,
        description="Local-first collaborative Markdown and LaTeX scratchpad relay.",
        lifespan=lifespan,
    )
    app.state.settings = resolved
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved.cors_origins),
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "X-Room-Token"],
        allow_credentials=False,
    )

    @app.middleware("http")
    async def require_room_token(request: Request, call_next):
        if request.method == "OPTIONS":
            return await call_next(request)
        if request.url.path.startswith("/api") and resolved.room_token:
            presented = request.headers.get("x-room-token") or request.query_params.get("token")
            if not token_matches(resolved.room_token, presented):
                return JSONResponse(
                    status_code=401,
                    content={
                        "error": {
                            "code": "unauthorized",
                            "message": "a valid room token is required",
                        }
                    },
                )
        return await call_next(request)

    @app.exception_handler(ScratchpadError)
    async def handle_scratchpad_error(_: Request, exc: ScratchpadError) -> JSONResponse:
        logger.info(
            "api.error",
            extra={"code": exc.code, "status": exc.status_code, "message": exc.message},
        )
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = [
            {
                "loc": ".".join(str(part) for part in error.get("loc", ())),
                "message": error.get("msg", "invalid value"),
                "type": error.get("type", "value_error"),
            }
            for error in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "request validation failed",
                    "details": details,
                }
            },
        )

    @app.get("/", tags=["ops"])
    async def index() -> dict[str, str]:
        return {
            "service": "crdt-latex-scratchpad",
            "version": __version__,
            "health": "/healthz",
            "docs": "/docs",
            "websocket": "/ws/rooms/{room_id}",
        }

    app.include_router(api_router)
    app.include_router(ws_router)
    return app
