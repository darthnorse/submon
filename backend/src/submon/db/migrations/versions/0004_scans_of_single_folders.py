"""Scans of single folders, and which gap of a batch a download is for"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("scan", sa.Column("folders", sa.JSON(), nullable=True))
    op.add_column("download", sa.Column("batch_item_id", sa.Integer(), nullable=True))
    op.add_column("download", sa.Column("wish", sa.JSON(), nullable=True))
    op.create_index(op.f("ix_download_batch_item_id"), "download", ["batch_item_id"], unique=False)
    op.execute(
        "UPDATE download SET (batch_item_id, wish) ="
        " (SELECT id, wish FROM batch_item WHERE download_id = download.id)"
    )
    op.drop_column("batch_item", "wish")
