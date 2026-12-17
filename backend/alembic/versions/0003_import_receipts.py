"""Persistent request receipts for the Workbench CSV import workflow."""
from alembic import op
import sqlalchemy as sa

revision = "0003_import_receipts"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "import_receipts",
        sa.Column("request_id", sa.String(80), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("import_jobs.id", ondelete="CASCADE"), nullable=False),
    )
    op.create_index("ix_import_receipts_job_id", "import_receipts", ["job_id"])


def downgrade():
    op.drop_index("ix_import_receipts_job_id", table_name="import_receipts")
    op.drop_table("import_receipts")
