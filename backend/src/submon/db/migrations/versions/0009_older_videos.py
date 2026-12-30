"""Subtitles for the videos that were there before"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("root", sa.Column("older_since", sa.DateTime(), nullable=True))
    op.add_column("batch", sa.Column("is_older", sa.Boolean(), server_default=sa.text("0"), nullable=False))
