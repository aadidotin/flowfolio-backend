"""Alembic environment wired to the app's settings and SQLModel.metadata."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection
from sqlmodel import SQLModel

from app.core.config import settings
from app.core.database import build_engine

# Import every model module here so autogenerate sees its tables.
# (Add one line per module as its phase lands.)
import app.modules.attachment.model  # noqa: F401
import app.modules.auth.model  # noqa: F401
import app.modules.email.model  # noqa: F401
import app.modules.live.model  # noqa: F401
import app.modules.member.model  # noqa: F401
import app.modules.note.model  # noqa: F401
import app.modules.relationship.model  # noqa: F401
import app.modules.tag.model  # noqa: F401
import app.modules.topic.model  # noqa: F401
import app.modules.user.model  # noqa: F401
import app.modules.workspace.model  # noqa: F401

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = SQLModel.metadata


def _configure(**kwargs: object) -> None:
    context.configure(
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
        **kwargs,  # type: ignore[arg-type]
    )


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of running against a database (`alembic upgrade --sql`)."""
    _configure(
        url=settings.database_url().render_as_string(hide_password=False),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_with_connection(connection: Connection) -> None:
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # Tests pass an existing connection (to the test database) via config.attributes.
    connection = config.attributes.get("connection")
    if connection is not None:
        _run_with_connection(connection)
        return

    engine = build_engine(settings.database_url())
    try:
        with engine.connect() as connection:
            _run_with_connection(connection)
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
