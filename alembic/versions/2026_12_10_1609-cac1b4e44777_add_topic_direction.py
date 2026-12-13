"""add topic direction

Revision ID: cac1b4e44777
Revises: a3bd9774df1e
Create Date: 2026-12-10 16:09:09.885366

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


# revision identifiers, used by Alembic.
revision: str = 'cac1b4e44777'
down_revision: Union[str, Sequence[str], None] = 'a3bd9774df1e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Nullable, no backfill: existing topics stay NULL ("right" on the client).
    op.add_column('topics', sa.Column('direction', sqlmodel.sql.sqltypes.AutoString(length=8), nullable=True))
    # Autogenerate does not detect check constraints; added by hand.
    op.create_check_constraint(
        op.f('ck_topics_direction'),
        'topics',
        "direction IS NULL OR direction IN ('left', 'right', 'up', 'down')",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f('ck_topics_direction'), 'topics', type_='check')
    op.drop_column('topics', 'direction')
