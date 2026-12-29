"""Subtitle sites that are off and keep their account"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("provider", sa.Column("is_on", sa.Boolean(), server_default=sa.text("1"), nullable=False))
