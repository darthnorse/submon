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

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session, sessionmaker

from submon import cli
from submon.config import Config, load_config
from submon.db import migrate as migrations
from submon.db import models
from submon.db.engine import open_database
from submon.db.migrate import MigrationFailed, backup, migrate


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(folder=tmp_path / "config", port=8383, web=None)


@pytest.fixture
def sessions(config: Config) -> Iterator[sessionmaker[Session]]:
    migrate(config)
    factory = open_database(config.database)
    yield factory
    factory.kw["bind"].dispose()


def add[T: models.Base](db: Session, row: T) -> T:
    db.add(row)
    db.flush()
    return row


def add_root(db: Session, path: bytes = b"/media/movies") -> models.Root:
    return add(db, models.Root(raw_path=path, name="Movies", media_type=models.MediaKind.MOVIE))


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
        tables = set(db.scalars(text("SELECT name FROM sqlite_master WHERE type = 'table'")))
    assert tables - {"alembic_version"} == {
        "root", "media_title", "title_key", "episode", "media_file", "media_file_title", "track",
        "subtitle_file", "language_result", "track_facts", "profile", "profile_rule",
        "profile_assignment", "coverage", "coverage_day", "scan", "event", "setting", "account", "session",
    }  # fmt: skip


def test_pragmas(sessions: sessionmaker[Session]) -> None:
    with sessions() as db:
        assert db.scalar(text("PRAGMA journal_mode")) == "wal"
        assert db.scalar(text("PRAGMA foreign_keys")) == 1
        assert db.scalar(text("PRAGMA busy_timeout")) == 10_000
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
        add(db, models.Scan(root_id=root.id, last_folder=folder, unreadable=[folder]))
    with sessions() as db:
        assert db.scalars(select(models.TitleKey).where(models.TitleKey.key == folder)).one().key == folder
        assert db.scalars(select(models.ProfileAssignment)).one().folder == folder
        scan = db.scalars(select(models.Scan)).one()
        assert (scan.last_folder, scan.unreadable) == (folder, [folder])


def test_times_read_back_in_utc(sessions: sessionmaker[Session]) -> None:
    local = datetime(2026, 12, 25, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    with sessions.begin() as db:
        add(db, models.Event(at=local, kind="added"))
    with sessions() as db:
        at = db.scalars(select(models.Event)).one().at
    assert at == local
    assert at.utcoffset() == timedelta(0)


def test_time_without_zone_is_refused(sessions: sessionmaker[Session]) -> None:
    with sessions() as db, pytest.raises(StatementError, match="time zone"):
        add(db, models.Event(at=datetime(2026, 12, 25), kind="added"))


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
        add(
            db,
            models.SubtitleFile(
                root_id=root.id, raw_path=b"A/A.srt", size=1, mtime_ns=1,
                match=models.Match.EXACT, media_file_id=file.id,
            ),
        )  # fmt: skip
        add(db, models.Event(at=datetime.now(UTC), kind="gone", media_file_id=file.id))
    with sessions.begin() as db:
        db.delete(db.scalars(select(models.MediaFile)).one())
    with sessions() as db:
        assert db.scalars(select(models.SubtitleFile)).one().media_file_id is None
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


def test_coverage_day_is_unique(sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as db:
        day = {"day": date(2026, 12, 25), "kind": models.MediaKind.MOVIE, "language": "en"}
        day["profile_id"] = add_rule(db).profile_id
        add(db, models.CoverageDay(**day))
        with pytest.raises(IntegrityError, match="UNIQUE"):
            add(db, models.CoverageDay(**day))
        db.rollback()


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
    factory = open_database(config.database)
    with factory.begin() as db:
        add_root(db)
    factory.kw["bind"].dispose()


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


def test_sixth_backup_removes_the_oldest(config: Config) -> None:
    with_a_row(config)
    made = [backup(config.database, config.backups) for _ in range(5)]
    assert backups(config) == sorted(made)
    sixth = backup(config.database, config.backups)
    assert backups(config) == sorted([*made[1:], sixth])


def test_backup_holds_what_is_only_in_the_write_ahead_log(config: Config) -> None:
    migrate(config)
    factory = open_database(config.database)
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


def test_failed_migration_restores(config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with_a_row(config)
    old = dump(config.database)
    # The commit leaves damage that a rollback cannot undo, so only the backup can.
    with_next_revision(
        monkeypatch,
        tmp_path,
        'op.execute("DELETE FROM root")',
        'op.execute("COMMIT")',
        'raise RuntimeError("broken step")',
    )
    with pytest.raises(MigrationFailed) as failure:
        migrate(config)
    [saved] = backups(config)
    assert str(saved) in str(failure.value)
    assert "broken step" in str(failure.value)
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
    for name in ("SUBMON_CONFIG", "SUBMON_PORT", "SUBMON_WEB"):
        monkeypatch.delenv(name, raising=False)
    assert load_config() == Config(folder=Path("/config"), port=8383, web=None)
    monkeypatch.setenv("SUBMON_CONFIG", str(tmp_path))
    monkeypatch.setenv("SUBMON_PORT", "9000")
    monkeypatch.setenv("SUBMON_WEB", str(tmp_path / "web"))
    config = load_config()
    assert config == Config(folder=tmp_path, port=9000, web=tmp_path / "web")
    assert (config.database, config.backups) == (tmp_path / "submon.db", tmp_path / "backups")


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
