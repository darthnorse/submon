import fcntl
import os
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import func, insert, select, text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session, sessionmaker

from submon import cli
from submon.config import Config, ConfigError, load_config
from submon.db import migrate as migrations
from submon.db import models
from submon.db.engine import open_database
from submon.db.migrate import MigrationFailed, backup, migrate
from submon.secrets_store import Vault, read_key


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(folder=tmp_path / "config", port=8383, web=None)


@pytest.fixture
def sessions(config: Config) -> Iterator[sessionmaker[Session]]:
    migrate(config)
    factory = open_database(config.database, Vault(read_key(config)))
    yield factory
    factory.kw["bind"].dispose()


def add[T: models.Base](db: Session, row: T) -> T:
    db.add(row)
    db.flush()
    return row


def add_server(db: Session, **values: Any) -> models.MediaServer:
    server = {"kind": models.ServerKind.PLEX, "address": "http://nas", "token": "s3cret", "name": "Home"}
    return add(db, models.MediaServer(**server | {"server_id": "1"} | values))


def add_root(db: Session, path: bytes = b"/media/movies") -> models.Root:
    server = db.scalars(select(models.MediaServer)).first() or add_server(db)
    return add(
        db,
        models.Root(
            server_id=server.id,
            raw_path=path,
            name="Movies",
            media_type=models.MediaKind.MOVIE,
            library_id="1",
            server_folder="/data/movies",
        ),
    )


def add_file(db: Session, root: models.Root, path: bytes = b"A/A.mkv") -> models.MediaFile:
    return add(db, models.MediaFile(root_id=root.id, raw_path=path, size=1, mtime_ns=1))


def add_rule(db: Session) -> models.ProfileRule:
    profile = add(db, models.Profile(name="Default", is_default=True))
    return add(db, models.ProfileRule(profile_id=profile.id, position=0, language="en", choices=["en"]))


def add_coverage(db: Session, file: models.MediaFile, rule: models.ProfileRule) -> models.Coverage:
    return add(
        db,
        models.Coverage(
            media_file_id=file.id,
            rule_id=rule.id,
            language="en",
            kind=models.MediaKind.MOVIE,
            profile_id=rule.profile_id,
            required=True,
            status=models.CoverageStatus.MISSING,
            reason="none",
        ),
    )


def count(db: Session, table: type[models.Base]) -> int:
    return db.scalar(select(func.count()).select_from(table)) or 0


def test_migrate_creates_schema_matching_models(sessions: sessionmaker[Session]) -> None:
    with sessions() as db:
        context = MigrationContext.configure(db.connection(), opts={"compare_type": True})
        assert compare_metadata(context, models.Base.metadata) == []
        tables = set(
            db.scalars(
                text("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
            )
        )
    assert tables - {"alembic_version"} == {
        "root", "media_title", "title_key", "episode", "media_file", "media_file_title", "track",
        "subtitle_file", "subtitle_video", "language_result", "track_facts", "profile", "profile_rule",
        "profile_assignment", "media_server", "coverage", "coverage_day", "scan", "event",
        "setting", "account", "session", "provider", "download",
        "timing_check", "batch", "batch_item", "server_subtitle",
    }  # fmt: skip


def test_ids_that_are_held_while_working_are_never_used_again(sessions: sessionmaker[Session]) -> None:
    query = "SELECT name FROM sqlite_master WHERE sql LIKE '%AUTOINCREMENT%'"
    with sessions() as db:
        found = set(db.scalars(text(query)))
    declared = models.Base.metadata.tables.values()
    assert found == {table.name for table in declared if table.dialect_options["sqlite"]["autoincrement"]}
    assert found == {
        "root",
        "scan",
        "media_file",
        "subtitle_file",
        "media_title",
        "profile",
        "download",
        "timing_check",
        "batch",
        "batch_item",
        "server_subtitle",
    }
    with sessions.begin() as db:
        first = add_root(db)
        first_id = first.id
        db.delete(first)
    with sessions() as db:
        assert add_root(db).id > first_id


def test_pragmas(sessions: sessionmaker[Session]) -> None:
    with sessions() as db:
        assert db.scalar(text("PRAGMA journal_mode")) == "wal"
        assert db.scalar(text("PRAGMA foreign_keys")) == 1
        assert db.scalar(text("PRAGMA busy_timeout")) == 30_000
        assert db.scalar(text("PRAGMA synchronous")) == 1
        db.add(models.Track(media_file_id=99, stream_index=0, kind=models.TrackKind.AUDIO, codec="aac"))
        with pytest.raises(IntegrityError):
            db.flush()


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE root SET health = 'fine'",
        "UPDATE root SET media_type = 'music'",
        "UPDATE media_file SET probe_state = 'done'",
        "UPDATE media_file SET identity = 'guessed'",
        "UPDATE coverage SET status = 'present'",
    ],
)
def test_unlisted_state_is_refused(sessions: sessionmaker[Session], statement: str) -> None:
    with sessions() as db:
        add_coverage(db, add_file(db, add_root(db)), add_rule(db))
        with pytest.raises(IntegrityError, match="CHECK"):
            db.execute(text(statement))


def test_paths_are_unique_by_bytes_and_shown_as_utf8(sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as db:
        root = add_root(db)
        first = add_file(db, root, b"caf\xe9.mkv")
        second = add_file(db, root, b"caf\xe8.mkv")
        assert first.path == second.path == "caf\ufffd.mkv"
        ids = first.id, second.id
    with sessions() as db:
        assert [db.get_one(models.MediaFile, i).raw_path for i in ids] == [b"caf\xe9.mkv", b"caf\xe8.mkv"]
        with pytest.raises(IntegrityError, match="UNIQUE"):
            add_file(db, db.scalars(select(models.Root)).one(), b"caf\xe9.mkv")


def test_names_that_are_not_utf8_survive_in_keys_and_positions(sessions: sessionmaker[Session]) -> None:
    folder = os.fsdecode(b"S\xe9ries/Show")
    with sessions.begin() as db:
        root = add_root(db)
        title = add(
            db,
            models.MediaTitle(
                kind=models.MediaKind.SERIES, name="Show", search_name="show", sort_name="show"
            ),
        )
        add(db, models.TitleKey(kind=models.MediaKind.SERIES, key=folder, title_id=title.id))
        profile_id = add_rule(db).profile_id
        add(db, models.ProfileAssignment(root_id=root.id, folder=folder, profile_id=profile_id))
        add(
            db,
            models.Scan(
                root_id=root.id, started_by=models.Actor.OWNER, last_folder=folder, unreadable=[folder]
            ),
        )
    with sessions() as db:
        assert db.scalars(select(models.TitleKey).where(models.TitleKey.key == folder)).one().key == folder
        assert db.scalars(select(models.ProfileAssignment)).one().folder == folder
        scan = db.scalars(select(models.Scan)).one()
        assert (scan.last_folder, scan.unreadable) == (folder, [folder])


def test_times_read_back_in_utc(sessions: sessionmaker[Session]) -> None:
    local = datetime(2026, 12, 25, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    with sessions.begin() as db:
        add(db, models.Event(at=local, kind="added", actor=models.Actor.OWNER))
    with sessions() as db:
        at = db.scalars(select(models.Event)).one().at
    assert at == local
    assert at.utcoffset() == timedelta(0)


def test_time_without_zone_is_refused(sessions: sessionmaker[Session]) -> None:
    with sessions() as db, pytest.raises(StatementError, match="time zone"):
        add(db, models.Event(at=datetime(2026, 12, 25), kind="added", actor=models.Actor.OWNER))


def test_one_link_per_file_title_and_episode(sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as db:
        file = add_file(db, add_root(db))
        title = add(
            db, models.MediaTitle(kind=models.MediaKind.SERIES, name="S", search_name="s", sort_name="s")
        )
        episode = add(db, models.Episode(title_id=title.id, season=1, number=1))
        links = [
            {"media_file_id": file.id, "title_id": title.id, "episode_id": e} for e in (None, episode.id)
        ]
        for link in links:
            add(db, models.MediaFileTitle(**link))
    for link in links:
        with sessions() as db, pytest.raises(IntegrityError, match="UNIQUE"):
            add(db, models.MediaFileTitle(**link))


@pytest.mark.parametrize("gone", [models.MediaFile, models.ProfileRule, models.Root])
def test_old_coverage_goes_with_its_file_or_rule(
    sessions: sessionmaker[Session], gone: type[models.Base]
) -> None:
    with sessions.begin() as db:
        add_coverage(db, add_file(db, add_root(db)), add_rule(db))
    with sessions.begin() as db:
        db.delete(db.scalars(select(gone)).one())
    with sessions() as db:
        assert count(db, models.Coverage) == 0


def test_history_and_subtitles_outlive_a_video(sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as db:
        root = add_root(db)
        file = add_file(db, root)
        subtitle = add(
            db,
            models.SubtitleFile(
                root_id=root.id, raw_path=b"A/A.srt", size=1, mtime_ns=1, match=models.Match.EXACT
            ),
        )
        add(db, models.SubtitleVideo(subtitle_file_id=subtitle.id, media_file_id=file.id))
        add(
            db,
            models.Event(at=datetime.now(UTC), kind="gone", actor=models.Actor.OWNER, media_file_id=file.id),
        )
    with sessions.begin() as db:
        db.delete(db.scalars(select(models.MediaFile)).one())
    with sessions() as db:
        assert count(db, models.SubtitleFile) == 1
        assert count(db, models.SubtitleVideo) == 0
        assert db.scalars(select(models.Event)).one().media_file_id is None


def test_assigned_profile_cannot_be_deleted(sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as db:
        root = add_root(db)
        profile_id = add_rule(db).profile_id
        add(db, models.ProfileAssignment(root_id=root.id, folder="Kids", profile_id=profile_id))
    with sessions() as db:
        db.delete(db.get_one(models.Profile, profile_id))
        with pytest.raises(IntegrityError):
            db.flush()


def test_picked_profile_cannot_be_deleted(sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as db:
        profile_id = add_rule(db).profile_id
        add_file(db, add_root(db)).pinned_profile_id = profile_id
    with sessions() as db:
        db.delete(db.get_one(models.Profile, profile_id))
        with pytest.raises(IntegrityError):
            db.flush()


def test_history_outlives_its_profile(sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as db:
        profile_id = add_rule(db).profile_id
        day = date(2026, 12, 24)
        kind = models.MediaKind.MOVIE
        add(db, models.CoverageDay(day=day, kind=kind, profile_id=profile_id, language="en", missing=3))
    with sessions.begin() as db:
        db.delete(db.get_one(models.Profile, profile_id))
    with sessions() as db:
        row = db.scalars(select(models.CoverageDay)).one()
        assert (row.profile_id, row.missing) == (None, 3)


def test_coverage_day_is_unique(sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as db:
        day = {"day": date(2026, 12, 25), "kind": models.MediaKind.MOVIE, "language": "en"}
        day["profile_id"] = add_rule(db).profile_id
        add(db, models.CoverageDay(**day))
        with pytest.raises(IntegrityError, match="UNIQUE"):
            add(db, models.CoverageDay(**day))
        db.rollback()


def test_a_day_has_one_count_of_all_profiles(sessions: sessionmaker[Session]) -> None:
    day = {"day": date(2026, 12, 25), "kind": models.MediaKind.MOVIE, "language": "en"}
    with sessions.begin() as db:
        # Those of deleted profiles have no profile either.
        for all_profiles in (False, False, True):
            add(db, models.CoverageDay(**day, all_profiles=all_profiles))
        with pytest.raises(IntegrityError, match="UNIQUE"):
            add(db, models.CoverageDay(**day, all_profiles=True))
        db.rollback()


def test_server_that_a_root_uses_cannot_be_deleted(sessions: sessionmaker[Session]) -> None:
    with sessions() as db:
        add_root(db)
        with pytest.raises(IntegrityError, match="FOREIGN KEY"):
            db.execute(text("DELETE FROM media_server"))
        with pytest.raises(IntegrityError, match="NOT NULL"):
            db.execute(text("UPDATE root SET server_id = NULL"))


def test_new_videos_wait_for_the_media_server(sessions: sessionmaker[Session]) -> None:
    with sessions() as db:
        assert add_file(db, add_root(db)).identity == models.Identity.PENDING


def test_database_errors_do_not_show_the_token(sessions: sessionmaker[Session]) -> None:
    with sessions() as db:
        assert "s3cret" not in repr(add_server(db))
        with pytest.raises(IntegrityError) as error:
            add_server(db, name=None)
    assert "s3cret" not in str(error.value)


REVISION = """
from alembic import op

revision = "next"
down_revision = {down!r}
branch_labels = None
depends_on = None


def upgrade() -> None:
{body}
"""


def with_next_revision(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *body: str) -> None:
    folder = tmp_path / "migrations"
    shutil.copytree(migrations.MIGRATIONS, folder, ignore=shutil.ignore_patterns("__pycache__"))
    head = migrations.head_revision()
    lines = "\n".join(f"    {line}" for line in body)
    (folder / "versions" / "next.py").write_text(REVISION.format(down=head, body=lines))
    monkeypatch.setattr(migrations, "MIGRATIONS", folder)


def dump(database: Path) -> list[str]:
    with closing(sqlite3.connect(database)) as connection:
        return list(connection.iterdump())


def backups(config: Config) -> list[Path]:
    return sorted(config.backups.glob("*")) if config.backups.exists() else []


def with_a_row(config: Config) -> None:
    migrate(config)
    factory = open_database(config.database, Vault(read_key(config)))
    with factory.begin() as db:
        add_root(db)
    factory.kw["bind"].dispose()


def modes(folder: Path) -> dict[str, str]:
    return {path.name: oct(path.stat().st_mode & 0o777) for path in folder.rglob("*") if path.is_file()}


@pytest.fixture
def open_umask() -> Iterator[None]:
    old = os.umask(0)
    yield
    os.umask(old)


@pytest.mark.usefixtures("open_umask")
def test_only_the_owner_can_read_the_database(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    created = []
    connect = sqlite3.connect

    def watched(database: str | Path, *args: Any, **options: Any) -> sqlite3.Connection:
        created.append(oct(Path(database).stat().st_mode & 0o777))
        return connect(database, *args, **options)

    with monkeypatch.context() as watching:
        watching.setattr(migrations.sqlite3, "connect", watched)
        migrate(config)
        with_next_revision(watching, tmp_path, 'op.execute("CREATE TABLE later (id INTEGER)")')
        migrate(config)
        backup(config.database, config.backups)
        factory = open_database(config.database, Vault(read_key(config)))
        with factory() as db:
            add_root(db)
            db.commit()
            found = modes(config.folder)
        factory.kw["bind"].dispose()
    assert {"submon.db", "submon.db-wal", "submon.db-shm"} < set(found)
    assert len(found) == 7
    assert set(found.values()) == {"0o600"}
    assert set(created) == {"0o600"}


def test_database_that_others_could_read_is_closed_to_them(config: Config) -> None:
    with_a_row(config)
    log = Path(f"{config.database}-wal")
    log.touch()
    for path in (config.database, log):
        path.chmod(0o644)
    migrate(config)
    assert set(modes(config.folder).values()) == {"0o600"}


def test_database_that_cannot_be_closed_to_others(config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    with_a_row(config)
    config.database.chmod(0o644)

    def refuse(path: Path, mode: int) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(Path, "chmod", refuse)
    assert f"{config.database} can be read by others" in fail_to_start(config)


def test_an_event_of_an_unknown_kind_is_not_stored(sessions: sessionmaker[Session]) -> None:
    """One would make the whole activity page fail."""
    with sessions() as db, pytest.raises(StatementError, match="forgotten"):
        db.execute(insert(models.Event), [{"at": datetime.now(UTC), "kind": "forgotten", "actor": "owner"}])


def test_backup_before_migration(config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with_a_row(config)
    old = dump(config.database)
    migrate(config)
    assert backups(config) == []

    with_next_revision(monkeypatch, tmp_path, 'op.execute("CREATE TABLE later (id INTEGER)")')
    migrate(config)
    [saved] = backups(config)
    assert dump(saved) == old
    assert "CREATE TABLE later (id INTEGER);" in dump(config.database)

    migrate(config)
    assert backups(config) == [saved]


def test_sixth_manual_backup_removes_the_oldest(config: Config) -> None:
    with_a_row(config)
    made = [backup(config.database, config.backups) for _ in range(5)]
    assert backups(config) == sorted(made)
    sixth = backup(config.database, config.backups)
    assert backups(config) == sorted([*made[1:], sixth])


def test_successful_upgrade_prunes_only_upgrade_backups(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with_a_row(config)
    manual = [backup(config.database, config.backups) for _ in range(5)]
    old = [config.backups / f"submon-upgrade-2020010{n}T000000000000Z-a-to-b.db" for n in range(1, 7)]
    for path in old:
        shutil.copy(manual[0], path)
    with_next_revision(monkeypatch, tmp_path, 'op.execute("CREATE TABLE later (id INTEGER)")')
    migrate(config)
    [new] = set(backups(config)) - {*manual, *old}
    assert backups(config) == sorted([*manual, *old[2:], new])


BROKEN = ('op.execute("DELETE FROM root")', 'raise RuntimeError("broken step")')


def fail_to_start(config: Config) -> str:
    with pytest.raises(MigrationFailed) as failure:
        migrate(config)
    return str(failure.value)


def rename_root(config: Config, name: str) -> None:
    with closing(sqlite3.connect(config.database)) as connection, connection:
        connection.execute("UPDATE root SET name = ?", (name,))


def test_repeated_failures_pile_up_nothing(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with_a_row(config)
    manual = backup(config.database, config.backups)
    old = dump(config.database)
    with_next_revision(monkeypatch, tmp_path, *BROKEN)
    messages = {fail_to_start(config) for _ in range(6)}
    assert len(messages) == 1
    [saved] = set(backups(config)) - {manual}
    assert str(saved) in messages.pop()
    assert manual.exists()
    assert dump(config.database) == dump(saved) == old


def test_database_used_between_failures_is_backed_up_again(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with_a_row(config)
    with_next_revision(monkeypatch, tmp_path, *BROKEN)
    fail_to_start(config)
    [first] = backups(config)
    before = dump(first)

    rename_root(config, "Films")
    changed = dump(config.database)
    fail_to_start(config)
    fail_to_start(config)
    [_, second] = backups(config)
    assert (dump(first), dump(second), dump(config.database)) == (before, changed, changed)


@pytest.mark.parametrize(
    "commit",
    [
        'op.execute("COMMIT")',
        "op.get_bind().connection.commit()",
        'op.get_bind().connection.driver_connection.executescript("SELECT 1")',
        'op.execute("ROLLBACK")',
    ],
)
def test_migration_that_ends_its_transaction_is_refused(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, commit: str
) -> None:
    with_a_row(config)
    old = dump(config.database)
    with monkeypatch.context() as broken:
        with_next_revision(broken, tmp_path, 'op.execute("DELETE FROM root")', commit)
        assert "not authorized" in fail_to_start(config)
    assert dump(config.database) == old
    migrate(config)


def test_failed_migration_does_not_show_stored_values(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with_a_row(config)
    copy = """op.get_bind().exec_driver_sql("INSERT INTO media_server (token) VALUES (?)", ("s3cret",))"""
    with_next_revision(monkeypatch, tmp_path, copy)
    message = fail_to_start(config)
    assert "NOT NULL" in message
    assert "s3cret" not in message
    assert "INSERT" not in message


def test_database_in_use_during_an_upgrade_keeps_what_is_written(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with_a_row(config)
    with_next_revision(monkeypatch, tmp_path, 'op.execute("CREATE TABLE later (id INTEGER)")')
    monkeypatch.setattr(migrations, "_LOCK_WAIT", 0.1)
    with closing(sqlite3.connect(config.database, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        other.execute("UPDATE root SET name = 'Films'")
        assert "database is locked" in fail_to_start(config)
        other.execute("COMMIT")
    assert backups(config) == []
    migrate(config)
    changed = dump(config.database)
    assert any("'Films'" in line for line in changed)
    assert "CREATE TABLE later (id INTEGER);" in changed


MIGRATE = """
import sys
from pathlib import Path
from submon.config import Config
from submon.db import migrate
migrate.MIGRATIONS = Path(sys.argv[2])
print("ready", flush=True)
sys.stdin.readline()
migrate.migrate(Config(folder=Path(sys.argv[1]), port=8383, web=None))
"""


@pytest.mark.parametrize("existing", [True, False])
def test_processes_that_start_together_upgrade_once(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, existing: bool
) -> None:
    if existing:
        with_a_row(config)
    slow = ("import time", "time.sleep(0.5)", 'op.execute("CREATE TABLE later (id INTEGER)")')
    with_next_revision(monkeypatch, tmp_path, *slow)
    command = [sys.executable, "-c", MIGRATE, str(config.folder), str(migrations.MIGRATIONS)]
    pipes: dict[str, Any] = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.PIPE)
    starting = [subprocess.Popen(command, text=True, **pipes) for _ in range(3)]
    for process in starting:
        assert process.stdout
        assert process.stdout.readline() == "ready\n"
    for process in starting:
        assert process.stdin
        process.stdin.write("\n")
        process.stdin.flush()
    results = [process.communicate(timeout=60)[1] for process in starting]
    assert [process.returncode for process in starting] == [0, 0, 0], results
    assert "CREATE TABLE later (id INTEGER);" in dump(config.database)
    assert len(backups(config)) == existing
    if existing:
        factory = open_database(config.database, Vault(read_key(config)))
        with factory() as db:
            assert count(db, models.Root) == 1
        factory.kw["bind"].dispose()


def test_waiting_for_another_upgrade_has_a_limit(config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    config.folder.mkdir()
    lock = config.folder / "upgrade.lock"
    monkeypatch.setattr(migrations, "_TURN_WAIT", 0.2)
    with lock.open("w") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        message = fail_to_start(config)
    assert str(lock) in message
    assert "Another SubMon" in message
    migrate(config)


def test_lock_file_that_cannot_be_opened(config: Config) -> None:
    lock = config.folder / "upgrade.lock"
    lock.mkdir(parents=True)
    assert f"{lock}: Is a directory" in fail_to_start(config)


def test_lock_file_that_cannot_be_locked(config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(file: int, how: int) -> None:
        raise OSError(37, "No locks available")

    monkeypatch.setattr(fcntl, "flock", refuse)
    assert f"{config.folder / 'upgrade.lock'}: No locks available" in fail_to_start(config)


def test_half_made_backups_are_removed(config: Config) -> None:
    with_a_row(config)
    config.backups.mkdir()
    upgrade = "submon-upgrade-20261225T101112000000Z-None-to-0001.partial"
    manual, recent = (f"submon-manual-2026122{n}T101112000000Z.partial" for n in (5, 6))
    kept = ["submon-upgrade-mine.partial", "other.partial", f"{upgrade}.txt", f"my {upgrade}"]
    for name in (upgrade, f"{upgrade}-journal", manual, recent, *kept):
        (config.backups / name).touch()
    os.utime(config.backups / manual, (1, 1))
    migrate(config)
    # Someone may be making the recent one at this moment.
    assert [path.name for path in backups(config)] == sorted([recent, *kept])


def test_upgrade_that_breaks_a_reference_is_undone(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with_a_row(config)
    old = dump(config.database)
    orphan = (
        "INSERT INTO scan VALUES "
        "(99, 'done', 'owner', 0, NULL, NULL, NULL, 0, 0, 0, 0, '[]', '[]', 0, NULL, 1, NULL)"
    )
    with_next_revision(monkeypatch, tmp_path, f'op.execute("{orphan}")')
    assert "point at nothing" in fail_to_start(config)
    assert dump(config.database) == old


def test_config_folder_that_cannot_be_made(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("")
    config = Config(folder=tmp_path / "file" / "config", port=8383, web=None)
    assert f"Cannot write to the config folder {config.folder}" in fail_to_start(config)


def test_config_folder_that_cannot_be_written(config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    with_a_row(config)

    # Permissions do not stop root, so the refusal is simulated.
    def refuse(**options: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(migrations.tempfile, "TemporaryFile", refuse)
    message = fail_to_start(config)
    assert f"Cannot write to the config folder {config.folder}: Permission denied" in message


def test_backup_holds_what_is_only_in_the_write_ahead_log(config: Config) -> None:
    migrate(config)
    factory = open_database(config.database, Vault(read_key(config)))
    with factory() as db:
        add_root(db)
        db.commit()
        saved = backup(config.database, config.backups)
    factory.kw["bind"].dispose()
    assert dump(saved) == dump(config.database)
    assert backups(config) == [saved]


def test_backup_of_a_missing_database_creates_nothing(config: Config) -> None:
    with pytest.raises(FileNotFoundError):
        backup(config.database, config.backups)
    assert not config.database.exists()
    assert backups(config) == []


def test_failed_migration_changes_nothing(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with_a_row(config)
    old = dump(config.database)
    with_next_revision(monkeypatch, tmp_path, *BROKEN)
    message = fail_to_start(config)
    [saved] = backups(config)
    assert str(saved) in message
    assert "broken step" in message
    assert dump(config.database) == old


def test_failed_first_migration_leaves_no_tables(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with_next_revision(monkeypatch, tmp_path, 'raise RuntimeError("broken step")')
    with pytest.raises(MigrationFailed, match="broken step"):
        migrate(config)
    assert dump(config.database) == ["BEGIN TRANSACTION;", "COMMIT;"]
    assert backups(config) == []


def test_database_newer_than_program(config: Config) -> None:
    with_a_row(config)
    with closing(sqlite3.connect(config.database)) as connection, connection:
        connection.execute("UPDATE alembic_version SET version_num = 'ffff'")
    old = config.database.read_bytes()
    with pytest.raises(MigrationFailed, match="newer version"):
        migrate(config)
    assert config.database.read_bytes() == old
    assert backups(config) == []


def test_file_that_is_not_a_database(config: Config) -> None:
    config.folder.mkdir()
    config.database.write_bytes(b"not a database, " * 100)
    with pytest.raises(MigrationFailed):
        migrate(config)
    assert config.database.read_bytes() == b"not a database, " * 100


def test_config_from_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("SUBMON_CONFIG", "SUBMON_PORT", "SUBMON_WEB", "SUBMON_MEDIA", "SUBMON_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    assert load_config() == Config(folder=Path("/config"), port=8383, web=None, media=Path("/media"))
    monkeypatch.setenv("SUBMON_CONFIG", str(tmp_path))
    monkeypatch.setenv("SUBMON_PORT", "9000")
    monkeypatch.setenv("SUBMON_WEB", str(tmp_path / "web"))
    monkeypatch.setenv("SUBMON_MEDIA", str(tmp_path / "media"))
    config = load_config()
    assert config == Config(tmp_path, port=9000, web=tmp_path / "web", media=tmp_path / "media")
    assert (config.database, config.backups) == (tmp_path / "submon.db", tmp_path / "backups")


def test_the_app_key_is_never_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUBMON_OPENSUBTITLES_KEY", " s3cret\n")
    assert load_config().opensubtitles_key == "s3cret"
    assert "s3cret" not in repr(load_config())
    monkeypatch.setenv("SUBMON_OPENSUBTITLES_KEY", "s3cret two")
    with pytest.raises(SystemExit) as caught:
        load_config()
    assert "s3cret" not in str(caught.value)
    monkeypatch.setenv("SUBMON_OPENSUBTITLES_KEY", "")
    assert load_config().opensubtitles_key is None


def test_the_app_key_of_a_published_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    built_in = tmp_path / "opensubtitles.key"
    monkeypatch.setenv("SUBMON_OPENSUBTITLES_KEY_FILE", str(built_in))
    monkeypatch.setenv("SUBMON_OPENSUBTITLES_KEY", "")
    assert load_config().opensubtitles_key is None
    built_in.write_text("built1n\n")
    assert load_config().opensubtitles_key == "built1n"
    monkeypatch.setenv("SUBMON_OPENSUBTITLES_KEY", "own")
    assert load_config().opensubtitles_key == "own"


@pytest.mark.parametrize("port", ["web", "0", "65536", "8383.5"])
def test_port_that_is_not_a_port(config: Config, monkeypatch: pytest.MonkeyPatch, port: str) -> None:
    monkeypatch.setenv("SUBMON_CONFIG", str(config.folder))
    monkeypatch.setenv("SUBMON_PORT", port)
    with pytest.raises(ConfigError, match=f"SUBMON_PORT must be a number from 1 to 65535, not '{port}'"):
        load_config()
    with_a_row(config)
    assert cli.main(["backup"]) == 0


def test_backup_command(
    config: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SUBMON_CONFIG", str(config.folder))
    assert cli.main(["backup"]) == 1
    assert "no database" in capsys.readouterr().err

    with_a_row(config)
    assert cli.main(["backup"]) == 0
    [saved] = backups(config)
    assert capsys.readouterr().out == f"{saved}\n"


def test_wheel_migrates_an_empty_folder(tmp_path: Path) -> None:
    project = Path(__file__).parents[1]
    subprocess.run(
        ["uv", "build", "--quiet", "--wheel", "--out-dir", str(tmp_path / "dist"), str(project)],
        check=True,
        timeout=100,
    )
    [wheel] = (tmp_path / "dist").glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(tmp_path / "site")
    script = (
        "from submon.config import load_config\n"
        "from submon.db import migrate\n"
        "migrate.migrate(load_config())\n"
        "print(migrate.__file__)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=os.environ | {"PYTHONPATH": str(tmp_path / "site"), "SUBMON_CONFIG": str(tmp_path / "config")},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    assert Path(result.stdout.strip()).is_relative_to(tmp_path / "site")
    assert (tmp_path / "config" / "submon.db").is_file()


def test_folders_from_before_may_not_be_written(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first = tmp_path / "first"
    shutil.copytree(
        migrations.MIGRATIONS,
        first,
        ignore=shutil.ignore_patterns(
            "__pycache__", "0002_*", "0003_*", "0004_*", "0005_*", "0006_*", "0007_*", "0008_*", "0009_*"
        ),
    )
    with monkeypatch.context() as before:
        before.setattr(migrations, "MIGRATIONS", first)
        migrate(config)
    with closing(sqlite3.connect(config.database)) as database, database:
        database.execute(
            "INSERT INTO media_server (id, kind, address, token, name, server_id)"
            " VALUES (1, 'plex', 'http://nas', x'00', 'Home', '1')"
        )
        database.execute(
            "INSERT INTO root (id, raw_path, path, server_id, name, media_type, library_id, library_gone,"
            " server_folder, exclusions, health)"
            " VALUES (7, x'2f6d', '/m', 1, 'Films', 'movie', '1', 0, '/data', '[]', 'ok')"
        )
    migrate(config)
    factory = open_database(config.database, Vault(read_key(config)))
    with factory() as db:
        old, new = db.get_one(models.Root, 7), add_root(db)
        assert (old.allowed_place, new.allowed_place) == (None, None)
        assert new.id == 8
    factory.kw["bind"].dispose()


def until(version: int, config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The database as that version of it was, with one video."""
    before = tmp_path / "before"
    newer = shutil.ignore_patterns("__pycache__", f"000[{version + 1}-9]_*")
    shutil.copytree(migrations.MIGRATIONS, before, ignore=newer)
    with monkeypatch.context() as patched:
        patched.setattr(migrations, "MIGRATIONS", before)
        migrate(config)
    # Not with the models, which have columns that came later.
    with closing(sqlite3.connect(config.database)) as database, database:
        database.execute(
            "INSERT INTO media_server (id, kind, address, token, name, server_id)"
            " VALUES (1, 'plex', 'http://nas', x'00', 'Home', '1')"
        )
        database.execute(
            "INSERT INTO root (id, raw_path, path, server_id, name, media_type, library_id, library_gone,"
            " server_folder, exclusions, health)"
            " VALUES (1, x'2f6d', '/m', 1, 'Films', 'movie', '1', 0, '/data', '[]', 'ok')"
        )
        database.execute(
            "INSERT INTO media_file (id, root_id, raw_path, path, size, mtime_ns, version, probe_state,"
            " identity, coverage_stale) VALUES (1, 1, x'61', 'a', 1, 1, 1, 'pending', 'pending', 1)"
        )


OLD_DOWNLOAD = (
    "INSERT INTO download (id, media_file_id, file_version, language, form, provider, candidate_id,"
    " candidate, state, saved_path, undoing, asked_at) VALUES"
    " (?, (SELECT id FROM media_file), 1, 'sv', 'full', 'p', '1', '{}', 'saved', 'A/A.sv.srt', 0,"
    " '2026-12-27')"
)


def test_downloads_from_before_there_were_several_at_once(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    until(2, config, monkeypatch, tmp_path)
    with closing(sqlite3.connect(config.database)) as database, database:
        database.execute(OLD_DOWNLOAD, (1,))
    migrate(config)
    factory = open_database(config.database, Vault(read_key(config)))
    with factory() as db:
        assert db.scalars(select(models.Download.saved_path)).all() == ["A/A.sv.srt"]
        assert count(db, models.Batch) == 0
    factory.kw["bind"].dispose()


def test_a_download_of_a_batch_from_before_knows_its_gap(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    until(3, config, monkeypatch, tmp_path)
    with closing(sqlite3.connect(config.database)) as database, database:
        database.executemany(OLD_DOWNLOAD, [(1,), (2,)])
        database.execute(
            "INSERT INTO batch (id, titles, asked_at, is_cancelled) VALUES (1, 1, '2026-12-27', 0)"
        )
        database.execute(
            "INSERT INTO batch_item (id, batch_id, media_file_id, language, state, tries, wish, download_id)"
            " VALUES (5, 1, (SELECT id FROM media_file), 'sv', 'taken', 0, '{\"a\": 1}', 2)"
        )
    migrate(config)
    factory = open_database(config.database, Vault(read_key(config)))
    with factory() as db:
        rows = db.execute(select(models.Download.id, models.Download.batch_item_id, models.Download.wish))
        assert [tuple(row) for row in rows] == [(1, None, None), (2, 5, {"a": 1})]
    factory.kw["bind"].dispose()


def test_nothing_is_automatic_after_an_update(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    until(5, config, monkeypatch, tmp_path)
    with closing(sqlite3.connect(config.database)) as database, database:
        database.execute(
            "INSERT INTO batch (id, titles, asked_at, is_cancelled) VALUES (1, 1, '2026-12-27', 0)"
        )
        database.execute(
            "INSERT INTO batch_item (id, batch_id, media_file_id, language, state, tries)"
            " VALUES (5, 1, 1, 'sv', 'waiting', 0)"
        )
    migrate(config)
    factory = open_database(config.database, Vault(read_key(config)))
    with factory() as db:
        assert db.scalars(select(models.Root.automatic_since)).all() == [None]
        assert db.scalars(select(models.MediaFile.automatic_version)).all() == [None]
        assert db.scalars(select(models.Batch.root_id)).all() == [None]
        item = db.scalars(select(models.BatchItem)).one()
        assert (item.id, item.language, item.file_version, item.first_try) == (5, "sv", None, None)
    factory.kw["bind"].dispose()


def test_no_older_videos_after_an_update(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    until(8, config, monkeypatch, tmp_path)
    with closing(sqlite3.connect(config.database)) as database, database:
        database.execute(
            "INSERT INTO batch (id, titles, asked_at, is_cancelled, root_id)"
            " VALUES (3, 0, '2026-12-29', 0, 1)"
        )
    migrate(config)
    factory = open_database(config.database, Vault(read_key(config)))
    with factory() as db:
        assert db.scalars(select(models.Root.older_since)).all() == [None]
        [batch] = db.scalars(select(models.Batch)).all()
        assert (batch.id, batch.root_id, batch.is_older) == (3, 1, False)
    factory.kw["bind"].dispose()


@pytest.mark.parametrize("vip", [False, True])
def test_the_account_from_before_there_were_several_sites(
    config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, vip: bool
) -> None:
    until(6, config, monkeypatch, tmp_path)
    vault = Vault(read_key(config))
    sealed = vault.seal("s3cret", "provider_account.password")
    with closing(sqlite3.connect(config.database)) as database, database:
        database.execute(
            "INSERT INTO provider_account (provider, user_name, password, vip, problem_code)"
            " VALUES ('opensubtitlescom', 'ann', ?, ?, 'auth')",
            (sealed, vip),
        )
        database.execute(
            "INSERT INTO batch (id, titles, asked_at, is_cancelled, held_by, retry_at)"
            " VALUES (1, 1, '2026-12-28', 0, 'rate_limit', '2026-12-29')"
        )
    migrate(config)
    factory = open_database(config.database, vault)
    with factory() as db:
        row = db.scalars(select(models.Provider)).one()
        assert (row.site, row.user_name, row.secret) == ("opensubtitlescom", "ann", "s3cret")
        assert (row.options.get("vip", False), row.problem_code) == (vip, "auth")
        assert db.scalars(select(models.Batch.held_by)).one() == "rate_limit"
    factory.kw["bind"].dispose()
