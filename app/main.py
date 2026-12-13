"""Application entry point: `uv run fastapi dev` (development) or uvicorn in
production (see deploy/note-maker-api.service)."""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI

from app.core.config import Settings, settings
from app.core.database import new_session
from app.core.logging import configure_logging
from app.exceptions import register_exception_handlers
from app.middlewares import register_middlewares
from app.middlewares.deprecation import DeprecationMiddleware, VersionDeprecation
from app.routers import v1
from app.routers.docs import add_versioned_docs

# Every public API version, each router carrying its own /api/<version> prefix.
# To add a version: create app/routers/v2.py and add "v2": v2.api_router here.
API_VERSIONS: dict[str, APIRouter] = {
    "v1": v1.api_router,
}

# Versions being retired, e.g. "v1": VersionDeprecation(date(2027, 1, 1), date(2027, 7, 1), "https://…").
# Their responses carry Deprecation/Sunset headers (policy: docs/Operations.md).
DEPRECATED_VERSIONS: dict[str, VersionDeprecation] = {}


def _lifespan(app_settings: Settings):  # type: ignore[no-untyped-def]
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Imported here: these import feature models, which import the app's core.
        from app.modules.email.outbox import OutboxWorker
        from app.modules.live.hub import Hub, listen_dsn

        worker = OutboxWorker(new_session) if app_settings.EMAIL_OUTBOX_WORKER else None
        if worker is not None:
            worker.start()
        hub = None
        if app_settings.LIVE_HUB:
            # Tests set app.state.live_hub_factory to use their own database.
            factory = getattr(app.state, "live_hub_factory", None) or (lambda: Hub(new_session, listen_dsn()))
            hub = factory()
            await hub.start()
        app.state.live_hub = hub
        try:
            yield
        finally:
            if hub is not None:
                await hub.stop()
            if worker is not None:
                worker.stop()

    return lifespan


def create_app(
    app_settings: Settings = settings,
    versions: Mapping[str, APIRouter] = API_VERSIONS,
    deprecated: Mapping[str, VersionDeprecation] = DEPRECATED_VERSIONS,
) -> FastAPI:
    # The app-wide docs are disabled; each version serves its own (see routers/docs.py).
    app = FastAPI(
        title=app_settings.APP_NAME,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        lifespan=_lifespan(app_settings),
    )
    register_middlewares(app, app_settings)
    if deprecated:
        app.add_middleware(DeprecationMiddleware, deprecated=deprecated)
    register_exception_handlers(app)
    for version, router in versions.items():
        app.include_router(router)
        if app_settings.docs_enabled:
            add_versioned_docs(app, version, router, title=app_settings.APP_NAME)
    return app


configure_logging(settings)
app = create_app()
