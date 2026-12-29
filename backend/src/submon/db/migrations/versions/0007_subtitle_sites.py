"""Several subtitle sites"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider",
        sa.Column("site", sa.String(), nullable=False),
        sa.Column("user_name", sa.String(), nullable=True),
        sa.Column("secret", sa.LargeBinary(), nullable=True),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.Column("problem_code", sa.String(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_provider")),
        sa.UniqueConstraint("site", name=op.f("uq_provider_site")),
    )
    op.execute(
        "INSERT INTO provider (site, user_name, secret, options, problem_code) "
        "SELECT provider, user_name, password, "
        "CASE WHEN vip THEN '{\"vip\": true}' ELSE '{}' END, problem_code FROM provider_account"
    )
    op.drop_table("provider_account")
