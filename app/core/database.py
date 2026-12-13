"""Database engine and the per-request session dependency."""

from collections.abc import Callable, Generator
from contextlib import AbstractContextManager

from sqlalchemy import URL, Engine
from sqlmodel import Session, SQLModel, create_engine

from app.core.config import settings

# Deterministic constraint names, so Alembic autogenerate produces stable,
# reviewable migrations (and constraints can be dropped by name later).
SQLModel.metadata.naming_convention = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def build_engine(url: URL) -> Engine:
    return create_engine(
        url,
        echo=settings.DATABASE_ECHO,
        pool_pre_ping=True,
        pool_size=settings.DATABASE_POOL_SIZE,
        max_overflow=settings.DATABASE_MAX_OVERFLOW,
        # Every connection works in UTC, whatever the server's default timezone is,
        # so TIMESTAMPTZ values are always read back as UTC.
        connect_args={"options": "-c timezone=utc"},
    )


engine = build_engine(settings.database_url())


def get_session() -> Generator[Session, None, None]:
    """One Session per request, shared by every repository used in that request.

    Services own the transaction (commit/rollback); this only guarantees the
    session is closed, which rolls back anything left uncommitted.
    """
    with Session(engine) as session:
        yield session


# Opens a session outside a request (background tasks, worker threads):
# `with factory() as session: ...`. Overridden in tests.
SessionFactory = Callable[[], AbstractContextManager[Session]]


def new_session() -> Session:
    return Session(engine)


def get_session_factory() -> SessionFactory:
    """FastAPI dependency for code that runs after the request's session is closed."""
    return new_session
