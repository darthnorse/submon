"""Subtitles that SubMon gets by itself"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("root", sa.Column("automatic_since", sa.DateTime(), nullable=True))
    op.add_column("root", sa.Column("automatic_accepted", sa.DateTime(), nullable=True))
    op.add_column("media_file", sa.Column("automatic_version", sa.Integer(), nullable=True))
    op.add_column("batch", sa.Column("root_id", sa.Integer(), nullable=True))
    op.create_index(op.f("ix_batch_root_id"), "batch", ["root_id"], unique=False)
    op.add_column("batch_item", sa.Column("file_version", sa.Integer(), nullable=True))
    op.add_column("batch_item", sa.Column("first_try", sa.DateTime(), nullable=True))
    op.add_column("batch_item", sa.Column("replaces_id", sa.Integer(), nullable=True))
    op.add_column(
        "timing_check",
        sa.Column("is_automatic", sa.Boolean(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("timing_check", sa.Column("corrected_by", sa.String(length=8), nullable=True))
    op.add_column(
        "download",
        sa.Column("replaced", sa.Boolean(), server_default=sa.text("0"), nullable=False),
    )
