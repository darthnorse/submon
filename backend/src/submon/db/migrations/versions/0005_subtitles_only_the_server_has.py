"""Subtitles that only the media server has"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "server_subtitle",
        sa.Column("media_file_id", sa.Integer(), nullable=False),
        sa.Column("ref", sa.String(), nullable=False),
        sa.Column("tag", sa.String(), nullable=True),
        sa.Column("title", sa.String(), nullable=True),
        sa.Column(
            "form",
            sa.Enum("full", "sdh", "forced", name="form", native_enum=False, create_constraint=True),
            nullable=False,
        ),
        sa.Column("ending", sa.String(), nullable=False),
        sa.Column("apart", sa.Boolean(), nullable=False),
        sa.Column("language", sa.String(), nullable=True),
        sa.Column(
            "state",
            sa.Enum(
                *(
                    "waiting",
                    "right",
                    "wrong_timing",
                    "unconfirmed",
                    "wrong_language",
                    "unreadable",
                    "beside",
                ),
                name="onserver",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("file_version", sa.Integer(), nullable=True),
        sa.Column("sha256", sa.String(), nullable=True),
        sa.Column("judged_at", sa.DateTime(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["media_file_id"],
            ["media_file.id"],
            name=op.f("fk_server_subtitle_media_file_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_server_subtitle")),
        sa.UniqueConstraint("media_file_id", "ref", name=op.f("uq_server_subtitle_media_file_id_ref")),
        sqlite_autoincrement=True,
    )
