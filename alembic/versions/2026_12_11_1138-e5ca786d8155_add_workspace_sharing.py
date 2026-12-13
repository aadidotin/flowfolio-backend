"""add workspace sharing

Collaboration phase 1 (docs/Collaboration_Design.md §3): members, invites, the
email outbox, email confirmation codes, per-person folding, note versions and
"last edited by". Existing data moves:
- every workspace gets its owner as `owner` member (colour 0), taking over the
  workspace's star, archive and last-opened values;
- every folded topic becomes folded for its workspace's owner.

Revision ID: e5ca786d8155
Revises: cac1b4e44777
Create Date: 2026-12-11 11:38:12.930457

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'e5ca786d8155'
down_revision: Union[str, Sequence[str], None] = 'cac1b4e44777'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('email_verification_codes',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('code_hash', sqlmodel.sql.sqltypes.AutoString(length=64), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('attempts', sa.Integer(), nullable=False),
    sa.Column('sent_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_email_verification_codes_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', name=op.f('pk_email_verification_codes'))
    )
    op.create_table('workspace_invites',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('workspace_id', sa.Uuid(), nullable=False),
    sa.Column('email', sqlmodel.sql.sqltypes.AutoString(length=320), nullable=False),
    sa.Column('role', sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False),
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('invited_by', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('accepted_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("role IN ('editor', 'viewer')", name=op.f('ck_workspace_invites_role_valid')),
    sa.CheckConstraint('email = lower(email)', name=op.f('ck_workspace_invites_email_lowercase')),
    sa.ForeignKeyConstraint(['invited_by'], ['users.id'], name=op.f('fk_workspace_invites_invited_by_users'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_workspace_invites_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_workspace_invites')),
    sa.UniqueConstraint('token_hash', name=op.f('uq_workspace_invites_token_hash'))
    )
    op.create_index('ix_workspace_invites_invited_by_created_at', 'workspace_invites', ['invited_by', 'created_at'], unique=False)
    op.create_index(op.f('ix_workspace_invites_workspace_id'), 'workspace_invites', ['workspace_id'], unique=False)
    op.create_index('uq_workspace_invites_open', 'workspace_invites', ['workspace_id', 'email'], unique=True, postgresql_where=sa.text('accepted_at IS NULL AND revoked_at IS NULL'))
    op.create_table('workspace_members',
    sa.Column('workspace_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('role', sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False),
    sa.Column('color', sa.SmallInteger(), nullable=False),
    sa.Column('is_starred', sa.Boolean(), nullable=False),
    sa.Column('is_archived', sa.Boolean(), nullable=False),
    sa.Column('last_opened_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("role IN ('owner', 'editor', 'viewer')", name=op.f('ck_workspace_members_role_valid')),
    sa.CheckConstraint('color >= 0 AND color < 3', name=op.f('ck_workspace_members_color_valid')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_workspace_members_user_id_users'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_workspace_members_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('workspace_id', 'user_id', name=op.f('pk_workspace_members')),
    sa.UniqueConstraint('workspace_id', 'color', name='uq_workspace_members_workspace_id_color')
    )
    op.create_index('ix_workspace_members_user_id_is_archived', 'workspace_members', ['user_id', 'is_archived'], unique=False)
    op.create_index('uq_workspace_members_one_owner', 'workspace_members', ['workspace_id'], unique=True, postgresql_where=sa.text("role = 'owner'"))
    op.create_table('email_outbox',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('to_address', sqlmodel.sql.sqltypes.AutoString(length=320), nullable=False),
    sa.Column('subject', sqlmodel.sql.sqltypes.AutoString(length=300), nullable=False),
    sa.Column('text_body', sa.Text(), nullable=False),
    sa.Column('html_body', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('attempts', sa.Integer(), nullable=False),
    sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('failed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_error', sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True),
    sa.Column('invite_id', sa.Uuid(), nullable=True),
    sa.ForeignKeyConstraint(['invite_id'], ['workspace_invites.id'], name=op.f('fk_email_outbox_invite_id_workspace_invites'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_email_outbox'))
    )
    op.create_index('ix_email_outbox_due', 'email_outbox', ['next_attempt_at'], unique=False, postgresql_where=sa.text('sent_at IS NULL AND failed_at IS NULL'))
    op.create_index(op.f('ix_email_outbox_invite_id'), 'email_outbox', ['invite_id'], unique=False)
    op.create_table('topic_collapsed',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('topic_id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['topic_id'], ['topics.id'], name=op.f('fk_topic_collapsed_topic_id_topics'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_topic_collapsed_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', 'topic_id', name=op.f('pk_topic_collapsed'))
    )
    op.create_index(op.f('ix_topic_collapsed_topic_id'), 'topic_collapsed', ['topic_id'], unique=False)

    # Data: owners become members, folding becomes the owner's.
    op.execute(
        """
        INSERT INTO workspace_members
            (workspace_id, user_id, role, color, is_starred, is_archived, last_opened_at, created_at)
        SELECT id, owner_id, 'owner', 0, is_starred, is_archived, last_opened_at, created_at
        FROM workspaces
        """
    )
    op.execute(
        """
        INSERT INTO topic_collapsed (user_id, topic_id)
        SELECT w.owner_id, t.id FROM topics t JOIN workspaces w ON w.id = t.workspace_id
        WHERE t.is_collapsed
        """
    )

    # Sent confirmation codes are counted in auth_attempts (resend limit).
    op.drop_constraint(op.f('ck_auth_attempts_kind_valid'), 'auth_attempts', type_='check')
    op.create_check_constraint(
        op.f('ck_auth_attempts_kind_valid'), 'auth_attempts', "kind IN ('login_failure', 'register', 'email_code')"
    )

    op.add_column('notes', sa.Column('version', sa.Integer(), server_default='1', nullable=False))
    op.add_column('notes', sa.Column('updated_by', sa.Uuid(), nullable=True))
    op.create_foreign_key(op.f('fk_notes_updated_by_users'), 'notes', 'users', ['updated_by'], ['id'], ondelete='SET NULL')
    op.create_index(op.f('ix_notes_updated_by'), 'notes', ['updated_by'], unique=False)
    op.add_column('topics', sa.Column('updated_by', sa.Uuid(), nullable=True))
    op.create_foreign_key(op.f('fk_topics_updated_by_users'), 'topics', 'users', ['updated_by'], ['id'], ondelete='SET NULL')
    op.create_index(op.f('ix_topics_updated_by'), 'topics', ['updated_by'], unique=False)
    op.drop_column('topics', 'is_collapsed')
    op.add_column('users', sa.Column('email_verified_at', sa.DateTime(timezone=True), nullable=True))
    op.drop_column('workspaces', 'is_starred')
    op.drop_column('workspaces', 'is_archived')
    op.drop_column('workspaces', 'last_opened_at')


def downgrade() -> None:
    """Downgrade schema."""
    # The owner's star/archive/last-opened and folding go back onto the rows;
    # other members, invites, codes and queued email are lost.
    op.add_column('workspaces', sa.Column('last_opened_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True))
    op.add_column('workspaces', sa.Column('is_archived', sa.BOOLEAN(), server_default=sa.false(), autoincrement=False, nullable=False))
    op.add_column('workspaces', sa.Column('is_starred', sa.BOOLEAN(), server_default=sa.false(), autoincrement=False, nullable=False))
    op.execute(
        """
        UPDATE workspaces w SET is_starred = m.is_starred, is_archived = m.is_archived,
                                last_opened_at = m.last_opened_at
        FROM workspace_members m WHERE m.workspace_id = w.id AND m.role = 'owner'
        """
    )
    op.alter_column('workspaces', 'is_archived', server_default=None)
    op.alter_column('workspaces', 'is_starred', server_default=None)
    op.drop_column('users', 'email_verified_at')
    op.add_column('topics', sa.Column('is_collapsed', sa.BOOLEAN(), server_default=sa.false(), autoincrement=False, nullable=False))
    op.execute(
        """
        UPDATE topics t SET is_collapsed = true FROM workspaces w, topic_collapsed c
        WHERE w.id = t.workspace_id AND c.topic_id = t.id AND c.user_id = w.owner_id
        """
    )
    op.alter_column('topics', 'is_collapsed', server_default=None)
    op.drop_index(op.f('ix_topics_updated_by'), table_name='topics')
    op.drop_constraint(op.f('fk_topics_updated_by_users'), 'topics', type_='foreignkey')
    op.drop_column('topics', 'updated_by')
    op.drop_index(op.f('ix_notes_updated_by'), table_name='notes')
    op.drop_constraint(op.f('fk_notes_updated_by_users'), 'notes', type_='foreignkey')
    op.drop_column('notes', 'updated_by')
    op.drop_column('notes', 'version')
    op.drop_index(op.f('ix_topic_collapsed_topic_id'), table_name='topic_collapsed')
    op.drop_table('topic_collapsed')
    op.drop_index(op.f('ix_email_outbox_invite_id'), table_name='email_outbox')
    op.drop_index('ix_email_outbox_due', table_name='email_outbox', postgresql_where=sa.text('sent_at IS NULL AND failed_at IS NULL'))
    op.drop_table('email_outbox')
    op.drop_index('uq_workspace_members_one_owner', table_name='workspace_members', postgresql_where=sa.text("role = 'owner'"))
    op.drop_index('ix_workspace_members_user_id_is_archived', table_name='workspace_members')
    op.drop_table('workspace_members')
    op.drop_index('uq_workspace_invites_open', table_name='workspace_invites', postgresql_where=sa.text('accepted_at IS NULL AND revoked_at IS NULL'))
    op.drop_index(op.f('ix_workspace_invites_workspace_id'), table_name='workspace_invites')
    op.drop_index('ix_workspace_invites_invited_by_created_at', table_name='workspace_invites')
    op.drop_table('workspace_invites')
    op.drop_table('email_verification_codes')
    op.execute("DELETE FROM auth_attempts WHERE kind = 'email_code'")
    op.drop_constraint(op.f('ck_auth_attempts_kind_valid'), 'auth_attempts', type_='check')
    op.create_check_constraint(
        op.f('ck_auth_attempts_kind_valid'), 'auth_attempts', "kind IN ('login_failure', 'register')"
    )
