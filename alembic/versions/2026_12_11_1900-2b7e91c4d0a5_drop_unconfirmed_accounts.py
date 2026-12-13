"""drop unconfirmed accounts

Accounts are now created only once the emailed sign-up code is entered
(pending_signups), so no account is ever unconfirmed. Deletes the accounts
that never confirmed their email, with everything they own (ON DELETE CASCADE,
as the old maintenance purge did; their stored files are then removed by the
maintenance command's orphan-file purge), and drops email_verification_codes.
The downgrade recreates that table empty; the deleted accounts don't come back.

Revision ID: 2b7e91c4d0a5
Revises: 15f4a3de8d5b
Create Date: 2026-12-11 19:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


# revision identifiers, used by Alembic.
revision: str = '2b7e91c4d0a5'
down_revision: Union[str, Sequence[str], None] = '15f4a3de8d5b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("DELETE FROM users WHERE email_verified_at IS NULL")
    op.drop_table('email_verification_codes')


def downgrade() -> None:
    """Downgrade schema."""
    op.create_table('email_verification_codes',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('code_hash', sqlmodel.sql.sqltypes.AutoString(length=64), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('attempts', sa.Integer(), nullable=False),
    sa.Column('sent_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_email_verification_codes_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', name=op.f('pk_email_verification_codes'))
    )
