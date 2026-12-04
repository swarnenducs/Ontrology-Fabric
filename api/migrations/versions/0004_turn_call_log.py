"""turn call log

Per-request underlying LLM/MCP call inventory on ``chat_session_log`` (names, timings, status — no bodies).
Frozen: plain sqlalchemy types only.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-04 15:40:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mssql

revision: str = '0004'
down_revision: Union[str, Sequence[str], None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('chat_session_log', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('call_log', sa.JSON().with_variant(mssql.JSON(), 'mssql'), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('chat_session_log', schema=None) as batch_op:
        batch_op.drop_column('call_log')
