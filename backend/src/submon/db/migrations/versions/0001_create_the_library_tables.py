"""Create the library tables"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "account",
        sa.Column("password_hash", sa.String(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_account_only_one")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_account")),
    )
    op.create_table(
        "media_server",
        sa.Column(
            "kind",
            sa.Enum("plex", "jellyfin", "emby", name="serverkind", native_enum=False, create_constraint=True),
            nullable=False,
        ),
        sa.Column("address", sa.String(), nullable=False),
        sa.Column("token", sa.LargeBinary(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("server_id", sa.String(), nullable=False),
        sa.Column("last_read", sa.DateTime(), nullable=True),
        sa.Column("problem", sa.String(), nullable=True),
        sa.Column("problem_code", sa.String(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_media_server")),
    )
    op.create_table(
        "profile",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("count_text", sa.Boolean(), nullable=False),
        sa.Column("count_picture", sa.Boolean(), nullable=False),
        sa.Column(
            "hearing_impaired",
            sa.Enum(
                "accept",
                "require",
                "reject",
                name="hearingimpaired",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_profile")),
        sa.UniqueConstraint("name", name=op.f("uq_profile_name")),
        sqlite_autoincrement=True,
    )
    op.create_table(
        "root",
        sa.Column("server_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column(
            "media_type",
            sa.Enum("movie", "series", name="mediakind", native_enum=False, create_constraint=True),
            nullable=False,
        ),
        sa.Column("library_id", sa.String(), nullable=False),
        sa.Column("library_gone", sa.Boolean(), nullable=False),
        sa.Column("server_folder", sa.String(), nullable=False),
        sa.Column("exclusions", sa.JSON(), nullable=False),
        sa.Column(
            "health",
            sa.Enum(
                "ok",
                "unavailable",
                "unrecognized",
                "empty",
                name="health",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("health_detail", sa.String(), nullable=True),
        sa.Column("last_complete_scan", sa.DateTime(), nullable=True),
        sa.Column("last_read", sa.DateTime(), nullable=True),
        sa.Column("raw_path", sa.LargeBinary(), nullable=False),
        sa.Column("path", sa.String(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["server_id"],
            ["media_server.id"],
            name=op.f("fk_root_server_id"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_root")),
        sa.UniqueConstraint("raw_path", name=op.f("uq_root_raw_path")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("root", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_root_server_id"), ["server_id"], unique=False)

    op.create_table(
        "session",
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("expires", sa.DateTime(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_session")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_session_token_hash")),
    )
    op.create_table(
        "setting",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_setting")),
        sa.UniqueConstraint("name", name=op.f("uq_setting_name")),
    )
    op.create_table(
        "track_facts",
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("facts", sa.JSON(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_track_facts")),
        sa.UniqueConstraint("key", name=op.f("uq_track_facts_key")),
    )
    op.create_table(
        "coverage_day",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum("movie", "series", name="mediakind", native_enum=False, create_constraint=True),
            nullable=False,
        ),
        sa.Column("profile_id", sa.Integer(), nullable=True),
        sa.Column("all_profiles", sa.Boolean(), nullable=False),
        sa.Column("language", sa.String(), nullable=False),
        sa.Column("embedded", sa.Integer(), nullable=False),
        sa.Column("external", sa.Integer(), nullable=False),
        sa.Column("both", sa.Integer(), nullable=False),
        sa.Column("missing", sa.Integer(), nullable=False),
        sa.Column("unknown", sa.Integer(), nullable=False),
        sa.Column("not_needed", sa.Integer(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["profile_id"], ["profile.id"], name=op.f("fk_coverage_day_profile_id"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_coverage_day")),
        sa.UniqueConstraint(
            "day", "kind", "profile_id", "language", name=op.f("uq_coverage_day_day_kind_profile_id_language")
        ),
    )
    with op.batch_alter_table("coverage_day", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_coverage_day_profile_id"), ["profile_id"], unique=False)
        batch_op.create_index(
            "uq_coverage_day_all_profiles",
            ["day", "kind", "language"],
            unique=True,
            sqlite_where=sa.text("all_profiles"),
        )

    op.create_table(
        "media_file",
        sa.Column("root_id", sa.Integer(), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("mtime_ns", sa.BigInteger(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("version_changed_at", sa.DateTime(), nullable=True),
        sa.Column("duration", sa.Double(), nullable=True),
        sa.Column("tracks_version", sa.Integer(), nullable=True),
        sa.Column(
            "probe_state",
            sa.Enum(
                "pending",
                "ok",
                "partial",
                "failed",
                name="probestate",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("probe_message", sa.String(), nullable=True),
        sa.Column("last_seen_scan", sa.Integer(), nullable=True),
        sa.Column("missing_since", sa.DateTime(), nullable=True),
        sa.Column(
            "identity",
            sa.Enum(
                "pending", "known", "unknown", name="identity", native_enum=False, create_constraint=True
            ),
            nullable=False,
        ),
        sa.Column("profile_id", sa.Integer(), nullable=True),
        sa.Column(
            "profile_source",
            sa.Enum(
                "title", "folder", "default", name="profilesource", native_enum=False, create_constraint=True
            ),
            nullable=True,
        ),
        sa.Column("pinned_profile_id", sa.Integer(), nullable=True),
        sa.Column("facts_id", sa.Integer(), nullable=True),
        sa.Column("coverage_stale", sa.Boolean(), nullable=False),
        sa.Column("raw_path", sa.LargeBinary(), nullable=False),
        sa.Column("path", sa.String(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["facts_id"], ["track_facts.id"], name=op.f("fk_media_file_facts_id"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["pinned_profile_id"],
            ["profile.id"],
            name=op.f("fk_media_file_pinned_profile_id"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"], ["profile.id"], name=op.f("fk_media_file_profile_id"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["root_id"], ["root.id"], name=op.f("fk_media_file_root_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_media_file")),
        sa.UniqueConstraint("root_id", "raw_path", name=op.f("uq_media_file_root_id_raw_path")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("media_file", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_media_file_coverage_stale"), ["coverage_stale"], unique=False)
        batch_op.create_index(batch_op.f("ix_media_file_facts_id"), ["facts_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_media_file_identity_version_changed_at"),
            ["identity", "version_changed_at"],
            unique=False,
        )
        batch_op.create_index(batch_op.f("ix_media_file_last_seen_scan"), ["last_seen_scan"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_media_file_pinned_profile_id"), ["pinned_profile_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_media_file_probe_state_mtime_ns"), ["probe_state", "mtime_ns"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_media_file_profile_id"), ["profile_id"], unique=False)

    op.create_table(
        "media_title",
        sa.Column(
            "kind",
            sa.Enum("movie", "series", name="mediakind", native_enum=False, create_constraint=True),
            nullable=False,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("search_name", sa.String(), nullable=False),
        sa.Column("sort_name", sa.String(), nullable=False),
        sa.Column("imdb_id", sa.String(), nullable=True),
        sa.Column("tmdb_id", sa.String(), nullable=True),
        sa.Column("tvdb_id", sa.String(), nullable=True),
        sa.Column("summary", sa.String(), nullable=True),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("source_version", sa.String(), nullable=True),
        sa.Column("poster_ref", sa.String(), nullable=True),
        sa.Column("background_ref", sa.String(), nullable=True),
        sa.Column("poster_file", sa.String(), nullable=True),
        sa.Column("background_file", sa.String(), nullable=True),
        sa.Column("artwork_version", sa.String(), nullable=True),
        sa.Column("opened_at", sa.DateTime(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_media_title")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("media_title", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_media_title_kind_name_year"), ["kind", "name", "year"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_media_title_opened_at"), ["opened_at"], unique=False)

    op.create_table(
        "profile_assignment",
        sa.Column("root_id", sa.Integer(), nullable=False),
        sa.Column("folder", sa.LargeBinary(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["profile_id"], ["profile.id"], name=op.f("fk_profile_assignment_profile_id"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["root_id"], ["root.id"], name=op.f("fk_profile_assignment_root_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_profile_assignment")),
        sa.UniqueConstraint("root_id", "folder", name=op.f("uq_profile_assignment_root_id_folder")),
    )
    with op.batch_alter_table("profile_assignment", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_profile_assignment_profile_id"), ["profile_id"], unique=False)

    op.create_table(
        "profile_rule",
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("language", sa.String(), nullable=False),
        sa.Column("choices", sa.JSON(), nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False),
        sa.Column("unless_audio", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["profile_id"], ["profile.id"], name=op.f("fk_profile_rule_profile_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_profile_rule")),
        sa.UniqueConstraint("profile_id", "language", name=op.f("uq_profile_rule_profile_id_language")),
    )
    op.create_table(
        "scan",
        sa.Column("root_id", sa.Integer(), nullable=False),
        sa.Column(
            "state",
            sa.Enum(
                "queued",
                "running",
                "done",
                "stopped",
                "failed",
                "needs_confirmation",
                name="scanstate",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column(
            "started_by",
            sa.Enum("schedule", "owner", "server", name="actor", native_enum=False, create_constraint=True),
            nullable=False,
        ),
        sa.Column("accept_changes", sa.Boolean(), nullable=False),
        sa.Column("started", sa.DateTime(), nullable=True),
        sa.Column("finished", sa.DateTime(), nullable=True),
        sa.Column("last_folder", sa.LargeBinary(), nullable=True),
        sa.Column("files_seen", sa.Integer(), nullable=False),
        sa.Column("added", sa.Integer(), nullable=False),
        sa.Column("changed", sa.Integer(), nullable=False),
        sa.Column("missing", sa.Integer(), nullable=False),
        sa.Column("unreadable", sa.JSON(), nullable=False),
        sa.Column("vanished", sa.JSON(), nullable=False),
        sa.Column("links_skipped", sa.Integer(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["root_id"], ["root.id"], name=op.f("fk_scan_root_id"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_scan")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("scan", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_scan_root_id_started"), ["root_id", "started"], unique=False)
        batch_op.create_index(
            "uq_scan_running", ["root_id"], unique=True, sqlite_where=sa.text("state = 'running'")
        )

    op.create_table(
        "coverage",
        sa.Column("media_file_id", sa.Integer(), nullable=False),
        sa.Column("rule_id", sa.Integer(), nullable=False),
        sa.Column("language", sa.String(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum("movie", "series", name="mediakind", native_enum=False, create_constraint=True),
            nullable=False,
        ),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "embedded",
                "external",
                "both",
                "missing",
                "unknown",
                "not_needed",
                name="coveragestatus",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["media_file_id"], ["media_file.id"], name=op.f("fk_coverage_media_file_id"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"], ["profile.id"], name=op.f("fk_coverage_profile_id"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"], ["profile_rule.id"], name=op.f("fk_coverage_rule_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_coverage")),
        sa.UniqueConstraint("media_file_id", "rule_id", name=op.f("uq_coverage_media_file_id_rule_id")),
    )
    with op.batch_alter_table("coverage", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_coverage_language_kind_profile_id_status"),
            ["language", "kind", "profile_id", "status"],
            unique=False,
        )
        batch_op.create_index(batch_op.f("ix_coverage_profile_id"), ["profile_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_coverage_rule_id"), ["rule_id"], unique=False)

    op.create_table(
        "episode",
        sa.Column("title_id", sa.Integer(), nullable=False),
        sa.Column("season", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["title_id"], ["media_title.id"], name=op.f("fk_episode_title_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_episode")),
        sa.UniqueConstraint("title_id", "season", "number", name=op.f("uq_episode_title_id_season_number")),
    )
    op.create_table(
        "subtitle_file",
        sa.Column("root_id", sa.Integer(), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("mtime_ns", sa.BigInteger(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("name_language", sa.String(), nullable=True),
        sa.Column(
            "form",
            sa.Enum("full", "sdh", "forced", name="form", native_enum=False, create_constraint=True),
            nullable=False,
        ),
        sa.Column(
            "match",
            sa.Enum("exact", "possible", "none", name="match", native_enum=False, create_constraint=True),
            nullable=False,
        ),
        sa.Column("last_seen_scan", sa.Integer(), nullable=True),
        sa.Column("missing_since", sa.DateTime(), nullable=True),
        sa.Column(
            "check_state",
            sa.Enum(
                "pending", "done", "not_text", name="checkstate", native_enum=False, create_constraint=True
            ),
            nullable=False,
        ),
        sa.Column("detector_version", sa.Integer(), nullable=True),
        sa.Column("language", sa.String(), nullable=True),
        sa.Column(
            "language_from",
            sa.Enum("name", "text", "both", name="languagefrom", native_enum=False, create_constraint=True),
            nullable=True,
        ),
        sa.Column("needs_review", sa.Boolean(), nullable=False),
        sa.Column("review_reason", sa.String(), nullable=True),
        sa.Column("raw_path", sa.LargeBinary(), nullable=False),
        sa.Column("path", sa.String(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["root_id"], ["root.id"], name=op.f("fk_subtitle_file_root_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_subtitle_file")),
        sa.UniqueConstraint("root_id", "raw_path", name=op.f("uq_subtitle_file_root_id_raw_path")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("subtitle_file", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_subtitle_file_check_state_detector_version"),
            ["check_state", "detector_version"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_subtitle_file_check_state_mtime_ns"), ["check_state", "mtime_ns"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_subtitle_file_last_seen_scan"), ["last_seen_scan"], unique=False)

    op.create_table(
        "title_key",
        sa.Column(
            "kind",
            sa.Enum("movie", "series", name="mediakind", native_enum=False, create_constraint=True),
            nullable=False,
        ),
        sa.Column("key", sa.LargeBinary(), nullable=False),
        sa.Column("title_id", sa.Integer(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["title_id"], ["media_title.id"], name=op.f("fk_title_key_title_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_title_key")),
        sa.UniqueConstraint("kind", "key", name=op.f("uq_title_key_kind_key")),
    )
    with op.batch_alter_table("title_key", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_title_key_title_id"), ["title_id"], unique=False)

    op.create_table(
        "track",
        sa.Column("media_file_id", sa.Integer(), nullable=False),
        sa.Column("stream_index", sa.Integer(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum("audio", "subtitle", name="trackkind", native_enum=False, create_constraint=True),
            nullable=False,
        ),
        sa.Column("codec", sa.String(), nullable=False),
        sa.Column("tag", sa.String(), nullable=True),
        sa.Column("title", sa.String(), nullable=True),
        sa.Column("language", sa.String(), nullable=True),
        sa.Column(
            "form",
            sa.Enum("full", "sdh", "forced", name="form", native_enum=False, create_constraint=True),
            nullable=True,
        ),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("forced", sa.Boolean(), nullable=False),
        sa.Column("hearing_impaired", sa.Boolean(), nullable=False),
        sa.Column("is_text", sa.Boolean(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["media_file_id"], ["media_file.id"], name=op.f("fk_track_media_file_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_track")),
        sa.UniqueConstraint(
            "media_file_id", "stream_index", name=op.f("uq_track_media_file_id_stream_index")
        ),
    )
    op.create_table(
        "event",
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column(
            "actor",
            sa.Enum("schedule", "owner", "server", name="actor", native_enum=False, create_constraint=True),
            nullable=False,
        ),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("title_id", sa.Integer(), nullable=True),
        sa.Column("episode_id", sa.Integer(), nullable=True),
        sa.Column("media_file_id", sa.Integer(), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["episode_id"], ["episode.id"], name=op.f("fk_event_episode_id"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["media_file_id"], ["media_file.id"], name=op.f("fk_event_media_file_id"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["title_id"], ["media_title.id"], name=op.f("fk_event_title_id"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_event")),
    )
    with op.batch_alter_table("event", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_event_at"), ["at"], unique=False)
        batch_op.create_index(batch_op.f("ix_event_episode_id"), ["episode_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_event_media_file_id"), ["media_file_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_event_title_id"), ["title_id"], unique=False)

    op.create_table(
        "language_result",
        sa.Column("subtitle_file_id", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("detector_version", sa.Integer(), nullable=False),
        sa.Column("language", sa.String(), nullable=True),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("confidence", sa.Double(), nullable=True),
        sa.Column("runner_up", sa.String(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["subtitle_file_id"],
            ["subtitle_file.id"],
            name=op.f("fk_language_result_subtitle_file_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_language_result")),
        sa.UniqueConstraint(
            "subtitle_file_id",
            "version",
            "detector_version",
            name=op.f("uq_language_result_subtitle_file_id_version_detector_version"),
        ),
    )
    op.create_table(
        "subtitle_video",
        sa.Column("subtitle_file_id", sa.Integer(), nullable=False),
        sa.Column("media_file_id", sa.Integer(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["media_file_id"],
            ["media_file.id"],
            name=op.f("fk_subtitle_video_media_file_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["subtitle_file_id"],
            ["subtitle_file.id"],
            name=op.f("fk_subtitle_video_subtitle_file_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_subtitle_video")),
        sa.UniqueConstraint(
            "subtitle_file_id",
            "media_file_id",
            name=op.f("uq_subtitle_video_subtitle_file_id_media_file_id"),
        ),
    )
    with op.batch_alter_table("subtitle_video", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_subtitle_video_media_file_id"), ["media_file_id"], unique=False)

    op.create_table(
        "media_file_title",
        sa.Column("media_file_id", sa.Integer(), nullable=False),
        sa.Column("title_id", sa.Integer(), nullable=False),
        sa.Column("episode_id", sa.Integer(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["episode_id"], ["episode.id"], name=op.f("fk_media_file_title_episode_id"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["media_file_id"],
            ["media_file.id"],
            name=op.f("fk_media_file_title_media_file_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["title_id"], ["media_title.id"], name=op.f("fk_media_file_title_title_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_media_file_title")),
    )
    with op.batch_alter_table("media_file_title", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_media_file_title_episode_id"), ["episode_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_media_file_title_media_file_id"), ["media_file_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_media_file_title_title_id"), ["title_id"], unique=False)
        batch_op.create_index(
            "uq_media_file_title_episode",
            ["media_file_id", "title_id", "episode_id"],
            unique=True,
            sqlite_where=sa.text("episode_id IS NOT NULL"),
        )
        batch_op.create_index(
            "uq_media_file_title_no_episode",
            ["media_file_id", "title_id"],
            unique=True,
            sqlite_where=sa.text("episode_id IS NULL"),
        )


def downgrade() -> None:
    raise NotImplementedError("restore the backup made before the upgrade")
