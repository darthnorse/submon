"""Save subtitles"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("root", sa.Column("allowed_place", sa.LargeBinary(), nullable=True))
    op.create_table(
        "provider_account",
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("user_name", sa.String(), nullable=False),
        sa.Column("password", sa.LargeBinary(), nullable=False),
        sa.Column("vip", sa.Boolean(), nullable=False),
        sa.Column("problem_code", sa.String(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_provider_account")),
        sa.UniqueConstraint("provider", name=op.f("uq_provider_account_provider")),
    )
    op.create_table(
        "download",
        sa.Column("media_file_id", sa.Integer(), nullable=False),
        sa.Column("file_version", sa.Integer(), nullable=False),
        sa.Column("language", sa.String(), nullable=False),
        sa.Column(
            "form",
            sa.Enum("full", "sdh", "forced", name="form", native_enum=False, create_constraint=True),
            nullable=False,
        ),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("candidate_id", sa.String(), nullable=False),
        sa.Column("candidate", sa.JSON(), nullable=False),
        sa.Column(
            "state",
            sa.Enum(
                *("waiting", "fetching", "checking", "asking", "saving"),
                *("saved", "refused", "failed", "undone"),
                name="downloadstate",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("question", sa.String(), nullable=True),
        sa.Column("detected", sa.JSON(), nullable=True),
        sa.Column("sync", sa.JSON(), nullable=True),
        sa.Column("content", sa.LargeBinary(), nullable=True),
        sa.Column("corrected", sa.LargeBinary(), nullable=True),
        sa.Column("ending", sa.String(), nullable=True),
        sa.Column("operation_id", sa.String(), nullable=True),
        sa.Column("saved_path", sa.LargeBinary(), nullable=True),
        sa.Column("undoing", sa.Boolean(), nullable=False),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.Column("retry_at", sa.DateTime(), nullable=True),
        sa.Column("asked_at", sa.DateTime(), nullable=False),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["media_file_id"],
            ["media_file.id"],
            name=op.f("fk_download_media_file_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_download")),
        sqlite_autoincrement=True,
    )
    op.create_index(op.f("ix_download_media_file_id"), "download", ["media_file_id"], unique=False)
    op.create_index(op.f("ix_download_state"), "download", ["state"], unique=False)
    op.create_table(
        "timing_check",
        sa.Column("subtitle_file_id", sa.Integer(), nullable=False),
        sa.Column("subtitle_version", sa.Integer(), nullable=False),
        sa.Column("media_file_id", sa.Integer(), nullable=False),
        sa.Column("file_version", sa.Integer(), nullable=False),
        sa.Column(
            "state",
            sa.Enum(
                *("waiting", "checking", "done", "failed", "cancelled"),
                *("correcting", "corrected", "undone"),
                name="checkoftiming",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("sync", sa.JSON(), nullable=True),
        sa.Column("content", sa.LargeBinary(), nullable=True),
        sa.Column("size", sa.Integer(), nullable=True),
        sa.Column("sha256", sa.String(), nullable=True),
        sa.Column("operation_id", sa.String(), nullable=True),
        sa.Column("undoing", sa.Boolean(), nullable=False),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.Column("asked_at", sa.DateTime(), nullable=False),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["media_file_id"],
            ["media_file.id"],
            name=op.f("fk_timing_check_media_file_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["subtitle_file_id"],
            ["subtitle_file.id"],
            name=op.f("fk_timing_check_subtitle_file_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timing_check")),
        sqlite_autoincrement=True,
    )
    for column in ("media_file_id", "state", "subtitle_file_id"):
        op.create_index(op.f(f"ix_timing_check_{column}"), "timing_check", [column], unique=False)
