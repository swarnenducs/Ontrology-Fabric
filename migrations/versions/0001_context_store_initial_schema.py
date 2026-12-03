"""context store initial schema

Tables of plan.md §9.3 plus chat_sessions / export_files (C6, C7) and the MSSQLCheckpointSaver tables
(§9.2). Frozen: uses only sqlalchemy types, never the app's model classes. Timestamps are stored UTC
(DATETIMEOFFSET on SQL Server); long text and JSON are NVARCHAR(max); blobs VARBINARY(max).

Revision ID: 0001
Revises: 
Create Date: 2026-12-03 20:11:34.206689

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mssql

# revision identifiers, used by Alembic.
revision: str = '0001'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('api_audit_log',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('actor', sa.String(length=160), nullable=False),
    sa.Column('method', sa.String(length=10), nullable=False),
    sa.Column('path', sa.String(length=512), nullable=False),
    sa.Column('status_code', sa.SmallInteger(), nullable=False),
    sa.Column('session_id', sa.String(length=64), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_api_audit_log'))
    )
    with op.batch_alter_table('api_audit_log', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_api_audit_log_actor_created_at'), ['actor', 'created_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_api_audit_log_created_at'), ['created_at'], unique=False)

    op.create_table('chat_sessions',
    sa.Column('session_id', sa.String(length=64), nullable=False),
    sa.Column('user_id', sa.String(length=128), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_activity_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint('session_id', name=op.f('pk_chat_sessions'))
    )
    with op.batch_alter_table('chat_sessions', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_chat_sessions_user_id_last_activity_at'), ['user_id', 'last_activity_at'], unique=False)

    op.create_table('lg_checkpoint_writes',
    sa.Column('thread_id', sa.String(length=64), nullable=False),
    sa.Column('checkpoint_ns', sa.String(length=255), nullable=False),
    sa.Column('checkpoint_id', sa.String(length=64), nullable=False),
    sa.Column('task_id', sa.String(length=64), nullable=False),
    sa.Column('idx', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('task_path', sa.String(length=255), nullable=False),
    sa.Column('channel', sa.String(length=255), nullable=False),
    sa.Column('type', sa.String(length=32), nullable=True),
    sa.Column('value', sa.LargeBinary().with_variant(mssql.VARBINARY(length='max'), 'mssql'), nullable=True),
    sa.PrimaryKeyConstraint('thread_id', 'checkpoint_ns', 'checkpoint_id', 'task_id', 'idx', name=op.f('pk_lg_checkpoint_writes'))
    )
    op.create_table('lg_checkpoints',
    sa.Column('thread_id', sa.String(length=64), nullable=False),
    sa.Column('checkpoint_ns', sa.String(length=255), nullable=False),
    sa.Column('checkpoint_id', sa.String(length=64), nullable=False),
    sa.Column('parent_checkpoint_id', sa.String(length=64), nullable=True),
    sa.Column('type', sa.String(length=32), nullable=True),
    sa.Column('checkpoint', sa.LargeBinary().with_variant(mssql.VARBINARY(length='max'), 'mssql'), nullable=False),
    sa.Column('metadata', sa.UnicodeText().with_variant(mssql.NVARCHAR(None), 'mssql'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('thread_id', 'checkpoint_ns', 'checkpoint_id', name=op.f('pk_lg_checkpoints'))
    )
    op.create_table('answer_feedback',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.String(length=128), nullable=False),
    sa.Column('session_id', sa.String(length=64), nullable=False),
    sa.Column('request_id', sa.String(length=64), nullable=False),
    sa.Column('rating', sa.SmallInteger(), nullable=False),
    sa.Column('comment', sa.UnicodeText().with_variant(mssql.NVARCHAR(None), 'mssql'), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint('rating IN (-1, 1)', name=op.f('ck_answer_feedback_rating')),
    sa.ForeignKeyConstraint(['session_id'], ['chat_sessions.session_id'], name=op.f('fk_answer_feedback_session_id_chat_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_answer_feedback')),
    sa.UniqueConstraint('user_id', 'request_id', name=op.f('uq_answer_feedback_user_id_request_id'))
    )
    op.create_table('chat_session_log',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.String(length=128), nullable=False),
    sa.Column('session_id', sa.String(length=64), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=True),
    sa.Column('request_id', sa.String(length=64), nullable=False),
    sa.Column('user_prompt', sa.UnicodeText().with_variant(mssql.NVARCHAR(None), 'mssql'), nullable=False),
    sa.Column('intent', sa.String(length=32), nullable=True),
    sa.Column('grounding_status', sa.String(length=32), nullable=True),
    sa.Column('strategy', sa.String(length=32), nullable=True),
    sa.Column('objects_used', sa.JSON().with_variant(mssql.JSON(), 'mssql'), nullable=True),
    sa.Column('metrics_used', sa.JSON().with_variant(mssql.JSON(), 'mssql'), nullable=True),
    sa.Column('generated_sql', sa.UnicodeText().with_variant(mssql.NVARCHAR(None), 'mssql'), nullable=True),
    sa.Column('answer_text', sa.UnicodeText().with_variant(mssql.NVARCHAR(None), 'mssql'), nullable=True),
    sa.Column('result_ref', sa.String(length=512), nullable=True),
    sa.Column('dialect', sa.String(length=16), nullable=True),
    sa.Column('app_env', sa.String(length=16), nullable=True),
    sa.Column('validation_issues', sa.JSON().with_variant(mssql.JSON(), 'mssql'), nullable=True),
    sa.Column('attempt_count', sa.Integer(), nullable=False),
    sa.Column('row_count', sa.Integer(), nullable=True),
    sa.Column('as_of_date', sa.Date().with_variant(sa.DATE(), 'mssql'), nullable=True),
    sa.Column('latency_ms', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['chat_sessions.session_id'], name=op.f('fk_chat_session_log_session_id_chat_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_chat_session_log')),
    sa.UniqueConstraint('request_id', name=op.f('uq_chat_session_log_request_id'))
    )
    with op.batch_alter_table('chat_session_log', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_chat_session_log_session_id_created_at'), ['session_id', 'created_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_chat_session_log_user_id'), ['user_id'], unique=False)

    op.create_table('context_snapshots',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.String(length=128), nullable=False),
    sa.Column('session_id', sa.String(length=64), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('summary_text', sa.UnicodeText().with_variant(mssql.NVARCHAR(None), 'mssql'), nullable=False),
    sa.Column('tokens_before', sa.Integer(), nullable=False),
    sa.Column('tokens_after', sa.Integer(), nullable=False),
    sa.Column('covered_through_request_id', sa.String(length=64), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['chat_sessions.session_id'], name=op.f('fk_context_snapshots_session_id_chat_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_context_snapshots')),
    sa.UniqueConstraint('session_id', 'version', name=op.f('uq_context_snapshots_session_id_version'))
    )
    op.create_table('export_files',
    sa.Column('file_id', sa.String(length=36), nullable=False),
    sa.Column('user_id', sa.String(length=128), nullable=False),
    sa.Column('session_id', sa.String(length=64), nullable=False),
    sa.Column('request_ids', sa.JSON().with_variant(mssql.JSON(), 'mssql'), nullable=False),
    sa.Column('format', sa.String(length=8), nullable=False),
    sa.Column('rel_path', sa.String(length=512), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("format IN ('pptx', 'pdf')", name=op.f('ck_export_files_format')),
    sa.ForeignKeyConstraint(['session_id'], ['chat_sessions.session_id'], name=op.f('fk_export_files_session_id_chat_sessions')),
    sa.PrimaryKeyConstraint('file_id', name=op.f('pk_export_files'))
    )
    with op.batch_alter_table('export_files', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_export_files_user_id'), ['user_id'], unique=False)

    op.create_table('ontology_backlog',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('session_id', sa.String(length=64), nullable=False),
    sa.Column('requested_concept', sa.UnicodeText().with_variant(mssql.NVARCHAR(None), 'mssql'), nullable=False),
    sa.Column('reason', sa.UnicodeText().with_variant(mssql.NVARCHAR(None), 'mssql'), nullable=True),
    sa.Column('suggested_object', sa.String(length=256), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['chat_sessions.session_id'], name=op.f('fk_ontology_backlog_session_id_chat_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ontology_backlog'))
    )
    with op.batch_alter_table('ontology_backlog', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_ontology_backlog_session_id'), ['session_id'], unique=False)

    op.create_table('session_summaries',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.String(length=128), nullable=False),
    sa.Column('session_id', sa.String(length=64), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=True),
    sa.Column('request_id', sa.String(length=64), nullable=True),
    sa.Column('summary_text', sa.UnicodeText().with_variant(mssql.NVARCHAR(None), 'mssql'), nullable=True),
    sa.Column('key_metrics_json', sa.JSON().with_variant(mssql.JSON(), 'mssql'), nullable=True),
    sa.Column('objects_used', sa.JSON().with_variant(mssql.JSON(), 'mssql'), nullable=True),
    sa.Column('not_documented_requests', sa.JSON().with_variant(mssql.JSON(), 'mssql'), nullable=True),
    sa.Column('clarifications', sa.JSON().with_variant(mssql.JSON(), 'mssql'), nullable=True),
    sa.Column('files_generated', sa.JSON().with_variant(mssql.JSON(), 'mssql'), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('attempts', sa.Integer(), nullable=False),
    sa.Column('covered_through_request_id', sa.String(length=64), nullable=True),
    sa.Column('trigger', sa.String(length=16), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("status IN ('pending', 'done', 'failed')", name=op.f('ck_session_summaries_status')),
    sa.CheckConstraint('"trigger" IS NULL OR "trigger" IN (\'end\', \'new_session\', \'idle\')', name=op.f('ck_session_summaries_trigger')),
    sa.ForeignKeyConstraint(['session_id'], ['chat_sessions.session_id'], name=op.f('fk_session_summaries_session_id_chat_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_session_summaries')),
    sa.UniqueConstraint('session_id', name=op.f('uq_session_summaries_session_id'))
    )
    with op.batch_alter_table('session_summaries', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_session_summaries_user_id_updated_at'), ['user_id', 'updated_at'], unique=False)



def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('session_summaries', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_session_summaries_user_id_updated_at'))

    op.drop_table('session_summaries')
    with op.batch_alter_table('ontology_backlog', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_ontology_backlog_session_id'))

    op.drop_table('ontology_backlog')
    with op.batch_alter_table('export_files', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_export_files_user_id'))

    op.drop_table('export_files')
    op.drop_table('context_snapshots')
    with op.batch_alter_table('chat_session_log', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_chat_session_log_user_id'))
        batch_op.drop_index(batch_op.f('ix_chat_session_log_session_id_created_at'))

    op.drop_table('chat_session_log')
    op.drop_table('answer_feedback')
    op.drop_table('lg_checkpoints')
    op.drop_table('lg_checkpoint_writes')
    with op.batch_alter_table('chat_sessions', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_chat_sessions_user_id_last_activity_at'))

    op.drop_table('chat_sessions')
    with op.batch_alter_table('api_audit_log', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_api_audit_log_created_at'))
        batch_op.drop_index(batch_op.f('ix_api_audit_log_actor_created_at'))

    op.drop_table('api_audit_log')
