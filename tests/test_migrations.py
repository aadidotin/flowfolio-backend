"""The Alembic migrations must produce exactly the schema the models describe."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine
from sqlmodel import SQLModel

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


def test_models_and_migrations_are_in_sync(engine: Engine) -> None:
    with engine.connect() as connection:
        context = MigrationContext.configure(
            connection, opts={"compare_type": True, "compare_server_default": True}
        )
        diff = compare_metadata(context, SQLModel.metadata)
    assert diff == [], f"Models differ from migrations; run `alembic revision --autogenerate`: {diff}"


def _config():  # type: ignore[no-untyped-def]
    from alembic.config import Config

    config = Config()
    config.set_main_option("script_location", "alembic")
    return config


def test_single_head_and_every_revision_has_a_downgrade() -> None:
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(_config())
    assert len(script.get_heads()) == 1, "Multiple heads: merge them before deploying"
    for revision in script.walk_revisions():
        source = Path(revision.path).read_text()
        body = source.split("def downgrade() -> None:", 1)[1]
        assert "op." in body, f"{revision.revision} has an empty downgrade"


@contextmanager
def scratch_database() -> Iterator[Engine]:
    """An empty database, dropped afterwards."""
    from sqlalchemy import create_engine, text

    from app.core.config import settings
    from app.core.database import build_engine

    name = f"{settings.DATABASE_NAME}_migrations_test"
    admin = create_engine(settings.database_url("postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    scratch = build_engine(settings.database_url(name))
    try:
        yield scratch
    finally:
        scratch.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def _migrate(engine: Engine, step, target: str) -> None:  # type: ignore[no-untyped-def]
    config = _config()
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        step(config, target)


def test_downgrade_to_base_and_upgrade_again() -> None:
    """Every migration can be rolled back and re-applied on a scratch database."""
    from alembic import command
    from sqlalchemy import inspect

    with scratch_database() as scratch:
        for target, step in (("head", command.upgrade), ("base", command.downgrade), ("head", command.upgrade)):
            _migrate(scratch, step, target)
            if target == "base":
                assert set(inspect(scratch).get_table_names()) <= {"alembic_version"}
        assert "attachments" in inspect(scratch).get_table_names()


BEFORE_TOPIC_DIRECTION = "a3bd9774df1e"
TOPIC_DIRECTION = "cac1b4e44777"


def test_topic_direction_migration() -> None:
    """Existing topics get NULL (no backfill); the check constraint rejects other
    values; the downgrade removes column and constraint."""
    from alembic import command
    from sqlalchemy import inspect, text
    from sqlalchemy.exc import IntegrityError

    def columns(engine: Engine) -> set[str]:
        return {column["name"] for column in inspect(engine).get_columns("topics")}

    with scratch_database() as scratch:
        _migrate(scratch, command.upgrade, BEFORE_TOPIC_DIRECTION)
        with scratch.begin() as conn:
            conn.execute(text("""
                INSERT INTO users (id, email, full_name, password_hash, is_active, created_at, updated_at)
                VALUES ('00000000-0000-0000-0000-000000000001', 'm@example.com', 'M', 'x', true, now(), now());
                INSERT INTO workspaces (id, owner_id, name, description, icon, color, is_starred, is_archived,
                                        created_at, updated_at)
                VALUES ('00000000-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000001',
                        'W', '', 'x', 'blue', false, false, now(), now());
                INSERT INTO topics (id, workspace_id, title, description, sort_order, position_x, position_y,
                                    is_collapsed, created_at, updated_at)
                VALUES ('00000000-0000-0000-0000-000000000003', '00000000-0000-0000-0000-000000000002',
                        'T', '', 0, 0, 0, false, now(), now());
            """))

        _migrate(scratch, command.upgrade, TOPIC_DIRECTION)
        with scratch.begin() as conn:
            assert conn.execute(text("SELECT direction FROM topics")).scalar_one() is None
            conn.execute(text("UPDATE topics SET direction = 'left'"))
        with pytest.raises(IntegrityError, match="ck_topics_direction"):
            with scratch.begin() as conn:
                conn.execute(text("UPDATE topics SET direction = 'diagonal'"))

        _migrate(scratch, command.downgrade, BEFORE_TOPIC_DIRECTION)
        assert "direction" not in columns(scratch)
        constraints = {c["name"] for c in inspect(scratch).get_check_constraints("topics")}
        assert "ck_topics_direction" not in constraints
        with scratch.connect() as conn:  # the topic itself survives
            assert conn.execute(text("SELECT count(*) FROM topics")).scalar_one() == 1


WORKSPACE_SHARING = "e5ca786d8155"


def test_workspace_sharing_migration() -> None:
    """Each workspace's owner becomes its owner member, keeping star, archive,
    last-opened and folding; existing accounts are unconfirmed. The downgrade
    puts the owner's state back on the workspace and topics."""
    from alembic import command
    from sqlalchemy import text

    user, ws, other_ws, folded, open_topic = (f"00000000-0000-0000-0000-00000000000{n}" for n in range(1, 6))
    with scratch_database() as scratch:
        _migrate(scratch, command.upgrade, TOPIC_DIRECTION)
        with scratch.begin() as conn:
            conn.execute(text(f"""
                INSERT INTO users (id, email, full_name, password_hash, is_active, created_at, updated_at)
                VALUES ('{user}', 'm@example.com', 'M', 'x', true, now(), now());
                INSERT INTO workspaces (id, owner_id, name, description, icon, color, is_starred, is_archived,
                                        last_opened_at, created_at, updated_at)
                VALUES ('{ws}', '{user}', 'W', '', 'x', 'blue', true, false, '2026-01-02T03:04:05Z', now(), now()),
                       ('{other_ws}', '{user}', 'O', '', 'x', 'blue', false, true, NULL, now(), now());
                INSERT INTO topics (id, workspace_id, title, description, sort_order, position_x, position_y,
                                    is_collapsed, created_at, updated_at)
                VALUES ('{folded}', '{ws}', 'F', '', 0, 0, 0, true, now(), now()),
                       ('{open_topic}', '{ws}', 'O', '', 1, 0, 0, false, now(), now());
                INSERT INTO notes (id, topic_id, title, content, content_format, content_text, created_at, updated_at)
                VALUES ('00000000-0000-0000-0000-000000000009', '{folded}', 'N', '{{}}', 'tiptap', '', now(), now());
            """))

        _migrate(scratch, command.upgrade, WORKSPACE_SHARING)
        with scratch.connect() as conn:
            rows = conn.execute(text(
                "SELECT workspace_id::text, user_id::text, role, color, is_starred, is_archived, last_opened_at IS NOT NULL"
                " FROM workspace_members ORDER BY workspace_id"
            )).all()
            assert [tuple(r) for r in rows] == [
                (ws, user, "owner", 0, True, False, True),
                (other_ws, user, "owner", 0, False, True, False),
            ]
            assert conn.execute(text("SELECT user_id::text, topic_id::text FROM topic_collapsed")).all() == [(user, folded)]
            assert conn.execute(text("SELECT email_verified_at FROM users")).scalar_one() is None
            assert conn.execute(text("SELECT version, updated_by FROM notes")).one() == (1, None)

        _migrate(scratch, command.downgrade, TOPIC_DIRECTION)
        with scratch.connect() as conn:
            assert conn.execute(text(
                "SELECT is_starred, is_archived, last_opened_at IS NOT NULL FROM workspaces ORDER BY id"
            )).all() == [(True, False, True), (False, True, False)]
            assert conn.execute(text("SELECT id::text FROM topics WHERE is_collapsed")).all() == [(folded,)]


BEFORE_DROP_UNCONFIRMED = "15f4a3de8d5b"
DROP_UNCONFIRMED = "2b7e91c4d0a5"


def test_unconfirmed_accounts_migration() -> None:
    """Accounts that never confirmed their email are deleted (with their data);
    the confirmation-code table goes; the downgrade brings back an empty one."""
    from alembic import command
    from sqlalchemy import inspect, text

    with scratch_database() as scratch:
        _migrate(scratch, command.upgrade, BEFORE_DROP_UNCONFIRMED)
        with scratch.begin() as conn:
            conn.execute(text("""
                INSERT INTO users (id, email, full_name, password_hash, is_active, email_verified_at,
                                   created_at, updated_at)
                VALUES ('00000000-0000-0000-0000-000000000001', 'yes@example.com', 'Y', 'x', true, now(),
                        now(), now()),
                       ('00000000-0000-0000-0000-000000000002', 'no@example.com', 'N', 'x', true, NULL,
                        now(), now());
                INSERT INTO workspaces (id, owner_id, name, description, icon, color, created_at, updated_at)
                VALUES ('00000000-0000-0000-0000-000000000003', '00000000-0000-0000-0000-000000000002',
                        'W', '', 'x', 'blue', now(), now());
                INSERT INTO email_verification_codes (user_id, code_hash, expires_at, attempts, sent_at)
                VALUES ('00000000-0000-0000-0000-000000000002', 'h', now(), 0, now());
            """))

        _migrate(scratch, command.upgrade, DROP_UNCONFIRMED)
        assert "email_verification_codes" not in inspect(scratch).get_table_names()
        with scratch.connect() as conn:
            assert conn.execute(text("SELECT email FROM users")).scalars().all() == ["yes@example.com"]
            assert conn.execute(text("SELECT count(*) FROM workspaces")).scalar_one() == 0

        _migrate(scratch, command.downgrade, BEFORE_DROP_UNCONFIRMED)
        assert "email_verification_codes" in inspect(scratch).get_table_names()
