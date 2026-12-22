"""Archive complete ontology sources independently of the live vector collection."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mssql

revision = "0005"
down_revision = "0004"
branch_labels = depends_on = None


def upgrade():
    text = sa.UnicodeText().with_variant(mssql.NVARCHAR(None), "mssql")
    op.create_table("ontology_versions",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("revision", sa.String(64), nullable=False, unique=True),
        sa.Column("filename", text, nullable=False),
        sa.Column("markdown", text, nullable=False),
        sa.Column("uploaded_by", text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", text),
        sa.Column("documents", sa.Integer()),
        sa.Column("status", sa.String(16), nullable=False))


def downgrade():
    op.drop_table("ontology_versions")
