"""session and summary leases

One turn per session (CM-30) and one summariser per session (SUM-20) through leases taken with an atomic
UPDATE; an expired lease frees the row after a crash (CM-31, SUM-23). Frozen: plain sqlalchemy types only.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-03 21:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0002'
down_revision: Union[str, Sequence[str], None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('chat_sessions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('lock_token', sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column('locked_until', sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table('session_summaries', schema=None) as batch_op:
        batch_op.add_column(sa.Column('lease_token', sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('session_summaries', schema=None) as batch_op:
        batch_op.drop_column('lease_until')
        batch_op.drop_column('lease_token')
    with op.batch_alter_table('chat_sessions', schema=None) as batch_op:
        batch_op.drop_column('locked_until')
        batch_op.drop_column('lock_token')
