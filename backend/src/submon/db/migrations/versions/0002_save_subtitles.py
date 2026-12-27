"""Save subtitles"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("root", sa.Column("may_write", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("root", sa.Column("allowed_place", sa.LargeBinary(), nullable=True))
