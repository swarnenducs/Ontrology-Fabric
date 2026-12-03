"""backlog triage

``PATCH /admin/backlog/{id}`` (plan.md §11a) records a triage decision on a NOT_DOCUMENTED backlog row:
status (open | accepted | rejected | done), a note and who decided. Existing rows become ``open``.
Frozen: plain sqlalchemy types only.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-03 23:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mssql

revision: str = '0003'
down_revision: Union[str, Sequence[str], None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('ontology_backlog', schema=None) as batch_op:
        batch_op.add_column(sa.Column('status', sa.String(length=16), nullable=False, server_default='open'))
        batch_op.add_column(sa.Column('triage_note', sa.UnicodeText().with_variant(mssql.NVARCHAR(None), 'mssql'), nullable=True))
        batch_op.add_column(sa.Column('triaged_by', sa.String(length=160), nullable=True))
        batch_op.add_column(sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('ontology_backlog', schema=None) as batch_op:
        batch_op.drop_column('updated_at')
        batch_op.drop_column('triaged_by')
        batch_op.drop_column('triage_note')
        batch_op.drop_column('status')
