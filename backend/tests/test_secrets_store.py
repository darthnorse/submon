"""Credentials in the database, and the key that opens them."""

import base64
import errno
import logging
import os
import sqlite3
import stat
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import insert, select, update
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import Session, sessionmaker

from api import browser, config_in, service_of, sessions_of
from fake_media_server import TOKEN
from home import OTHER_TOKEN, Home, at_home, read_server
from library_db import add_root, opened
from submon import cli
from submon.api.app import create_app
from submon.api.routes import servers as server_routes
from submon.config import Config, load_config
from submon.db.engine import open_database
from submon.db.migrate import backup, migrate
from submon.db.models import MediaServer
from submon.secrets_store import KeyUnusable, Vault, prepare_key, read_key
from submon.worker import supervisor

KEY = bytes(range(32))
FOR = "media_server.token"


@pytest.fixture
def config(tmp_path: Path) -> Config:
    config = config_in(tmp_path)
    config.folder.mkdir()
    return config


@pytest.fixture
def sessions(config: Config) -> Iterator[sessionmaker[Session]]:
    with opened(config.folder) as found:
        yield found


@pytest.fixture
def home(tmp_path: Path) -> Iterator[Home]:
    with at_home(tmp_path) as found:
        yield found


def raw_token(config: Config) -> Any:
    with closing(sqlite3.connect(config.database)) as connection:
        [(value,)] = connection.execute("SELECT token FROM media_server")
        return value


def put_raw(config: Config, value: object) -> None:
    with closing(sqlite3.connect(config.database)) as connection, connection:
        connection.execute("UPDATE media_server SET token = ?", (value,))


def forms(secret: bytes) -> set[bytes]:
    """As it is, and as it could be written in a text."""
    return {secret, secret.hex().encode(), base64.b64encode(secret), base64.urlsafe_b64encode(secret)}


def holding(folder: Path, secret: bytes) -> set[str]:
    files = [path for path in folder.rglob("*") if path.is_file()]
    return {path.name for path in files if any(form in path.read_bytes() for form in forms(secret))}


def test_a_value_comes_back_only_as_what_it_was_for() -> None:
    vault = Vault(KEY)
    sealed = vault.seal("tökén", FOR)
    assert vault.reveal(sealed, FOR) == "tökén"
    assert vault.reveal(sealed, "provider.password") is None
    assert Vault(bytes(32)).reveal(sealed, FOR) is None


def test_equal_values_are_stored_differently() -> None:
    vault = Vault(KEY)
    assert len({vault.seal("token", FOR) for _ in range(100)}) == 100


def test_every_changed_or_missing_byte_is_noticed() -> None:
    vault = Vault(KEY)
    sealed = vault.seal("token", FOR)
    for place in range(len(sealed)):
        changed = bytearray(sealed)
        changed[place] ^= 1
        assert vault.reveal(bytes(changed), FOR) is None
        assert vault.reveal(sealed[:place], FOR) is None
    assert vault.reveal(sealed + b"\0", FOR) is None


@pytest.mark.parametrize("stored", ["token", "", b"", b"token", b"\x01", 7, None])
def test_what_was_not_encrypted_is_no_value(stored: object) -> None:
    assert Vault(KEY).reveal(stored, FOR) is None


def test_the_vault_does_not_show_its_key() -> None:
    vault = Vault(KEY)
    assert not any(form.decode("latin-1") in f"{vault!r} {vault}" for form in forms(KEY))
    assert repr(KEY) not in f"{vault!r} {vars(vault)}"


@pytest.mark.parametrize("length", [0, 16, 31, 33])
def test_a_vault_needs_a_whole_key(length: int) -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        Vault(bytes(length))


def test_every_way_to_store_a_token_encrypts_it(config: Config, sessions: sessionmaker[Session]) -> None:
    add_root(sessions, config.folder)
    values: dict[str, Any] = {"kind": "plex", "address": "http://nas", "name": "Home", "server_id": "2"}

    def by_attribute(db: Session) -> None:
        db.scalars(select(MediaServer)).one().token = TOKEN

    writes: tuple[Callable[[Session], object], ...] = (
        by_attribute,
        lambda db: db.execute(update(MediaServer).values(token=TOKEN)),
        lambda db: db.execute(insert(MediaServer).values(token=TOKEN, **values)),
        lambda db: db.execute(insert(MediaServer), [{"token": TOKEN, **values}]),
        lambda db: db.add(MediaServer(token=TOKEN, **values)),
    )
    for write in writes:
        with sessions.begin() as db:
            write(db)
        with sessions() as db:
            assert TOKEN in db.scalars(select(MediaServer.token)).all()
        assert holding(config.folder, TOKEN.encode()) == set()


def test_tokens_cannot_be_compared_in_a_statement() -> None:
    for compare in (
        lambda: MediaServer.token == TOKEN,
        lambda: MediaServer.token != TOKEN,
        lambda: MediaServer.token.in_([TOKEN]),
        lambda: MediaServer.token.startswith("a"),
    ):
        with pytest.raises(TypeError, match="cannot be compared"):
            compare()


def test_without_the_key_nothing_is_stored_or_read(config: Config, sessions: sessionmaker[Session]) -> None:
    add_root(sessions, config.folder)
    before = raw_token(config)
    keyless = open_database(config.database)
    try:
        with keyless() as db, pytest.raises(StatementError, match="without the key") as error:
            db.execute(update(MediaServer).values(token=TOKEN))
        assert TOKEN not in str(error.value)
        with keyless() as db, pytest.raises(RuntimeError, match="without the key"):
            db.scalars(select(MediaServer)).all()
    finally:
        keyless.kw["bind"].dispose()
    assert raw_token(config) == before


def test_the_key_is_made_once_for_its_owner_only(config: Config) -> None:
    old = os.umask(0)
    try:
        prepare_key(config)
    finally:
        os.umask(old)
    path = config.folder / "secret.key"
    key = path.read_bytes()
    assert (len(key), path.stat().st_mode & 0o777) == (32, 0o600)
    prepare_key(config)
    assert read_key(config) == key
    assert [each.name for each in config.folder.iterdir()] == ["secret.key"]


def test_the_key_is_on_the_disk_and_private_before_it_has_its_name(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = config.folder / "secret.key"
    synced: list[tuple[bool, bool, int]] = []
    fsync = os.fsync

    def watched(file: int) -> None:
        there = os.fstat(file)
        synced.append((os.path.isdir(file), path.exists(), there.st_mode & 0o077))  # noqa: PTH112
        fsync(file)

    monkeypatch.setattr(os, "fsync", watched)
    prepare_key(config)
    (content, folder) = synced
    assert content == (False, False, 0)
    assert folder[:2] == (True, True)


def test_a_start_that_was_interrupted_does_not_block_the_next(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(file: int) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as full:
        full.setattr(os, "fsync", fail)
        with pytest.raises(KeyUnusable, match="No space left on device"):
            prepare_key(config)
    assert list(config.folder.iterdir()) == []
    # As after a power cut.
    (config.folder / "secret.key.partial").write_bytes(b"half")
    prepare_key(config)
    assert len(read_key(config)) == 32
    assert [each.name for each in config.folder.iterdir()] == ["secret.key"]


@pytest.mark.parametrize("number", [errno.EINVAL, errno.ENOTSUP, errno.EIO])
@pytest.mark.parametrize("folder", [True, False])
def test_a_file_system_that_cannot_flush_a_folder(
    config: Config, monkeypatch: pytest.MonkeyPatch, number: int, folder: bool
) -> None:
    fsync = os.fsync

    def refuse(file: int) -> None:
        if stat.S_ISDIR(os.fstat(file).st_mode) == folder:
            raise OSError(number, os.strerror(number))
        fsync(file)

    monkeypatch.setattr(os, "fsync", refuse)
    if folder and number != errno.EIO:
        prepare_key(config)
        assert len(read_key(config)) == 32
    else:
        with pytest.raises(KeyUnusable, match=os.strerror(number)):
            prepare_key(config)


START = """
import hashlib, sys
from pathlib import Path
from submon.config import Config
from submon.db.migrate import migrate
from submon.secrets_store import read_key
config = Config(folder=Path(sys.argv[1]), port=8383, web=None)
print("ready", flush=True)
sys.stdin.readline()
migrate(config)
print(hashlib.sha256(read_key(config)).hexdigest())
"""


def test_processes_that_start_together_have_one_key(config: Config) -> None:
    pipes: dict[str, Any] = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.PIPE)
    command = [sys.executable, "-c", START, str(config.folder)]
    starting = [subprocess.Popen(command, text=True, **pipes) for _ in range(3)]
    for process in starting:
        assert process.stdout
        assert process.stdout.readline() == "ready\n"
    for process in starting:
        assert process.stdin
        process.stdin.write("\n")
        process.stdin.flush()
    results = [process.communicate(timeout=60) for process in starting]
    assert [process.returncode for process in starting] == [0, 0, 0], results
    assert len({out for out, _ in results}) == 1


def test_a_key_that_others_could_read_is_closed_to_them(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = config.folder / "secret.key"
    path.write_bytes(KEY)
    path.chmod(0o644)
    with monkeypatch.context() as refusing:

        def refuse(path: Path, mode: int) -> None:
            raise PermissionError(1, "Operation not permitted")

        refusing.setattr(Path, "chmod", refuse)
        with pytest.raises(KeyUnusable, match="can be read by others"):
            prepare_key(config)
    prepare_key(config)
    assert path.stat().st_mode & 0o777 == 0o600


def test_a_private_key_behind_a_link_is_left_alone(config: Config, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.write_bytes(KEY)
    target.chmod(0o400)
    (config.folder / "secret.key").symlink_to(target)
    prepare_key(config)
    assert (read_key(config), target.stat().st_mode & 0o777) == (KEY, 0o400)


def make_short(path: Path) -> None:
    path.write_bytes(KEY[:31])


def make_long(path: Path) -> None:
    path.write_bytes(KEY + b"\n")


def make_empty(path: Path) -> None:
    path.touch()


def make_folder(path: Path) -> None:
    path.mkdir()


def make_dangling(path: Path) -> None:
    path.symlink_to("away")


@pytest.mark.parametrize("named", [True, False])
@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (make_short, "32 bytes"),
        (make_long, "32 bytes"),
        (make_empty, "32 bytes"),
        (make_folder, "Is a directory"),
        (make_dangling, "No such file"),
    ],
)
def test_a_key_that_cannot_be_used_stops_the_start(
    config: Config,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    named: bool,
    make: Callable[[Path], None],
    reason: str,
) -> None:
    path = tmp_path / "docker-secret" if named else config.folder / "secret.key"
    make(path)
    before = path.lstat()
    if named:
        config = replace(config, key_file=path)
    with browser(create_app(config)) as client:
        service_of(client).wait(20)
        assert client.get("/healthz").status_code == 200
        answer = client.get("/readyz")
    error = answer.json()["error"]
    assert (answer.status_code, error["code"], error["retryable"]) == (503, "key_unusable", False)
    assert reason in error["message"]
    assert ("SUBMON_KEY_FILE" if named else "secret.key") in error["message"]
    assert str(tmp_path) not in answer.text
    assert reason in caplog.text
    assert not any(repr(KEY[:31])[2:-1] in text for text in (caplog.text, answer.text))
    after = path.lstat()
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )
    assert not config.database.exists()


def test_a_key_without_permission_to_read_it(config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    prepare_key(config)
    key = (config.folder / "secret.key").read_bytes()

    # Permissions do not stop root, so the refusal is simulated.
    def refuse(path: Path, *args: object) -> None:
        raise PermissionError(13, "Permission denied", str(path))

    with monkeypatch.context() as refusing:
        refusing.setattr(Path, "open", refuse)
        with pytest.raises(KeyUnusable, match="Permission denied"):
            prepare_key(config)
    assert read_key(config) == key


def test_a_named_key_file_is_used_as_it_is(config: Config, tmp_path: Path) -> None:
    named = tmp_path / "docker-secret"
    named.write_bytes(KEY)
    # As Docker mounts them.
    named.chmod(0o444)
    config = replace(config, key_file=named)
    migrate(config)
    assert read_key(config) == KEY
    assert named.stat().st_mode & 0o777 == 0o444
    assert not (config.folder / "secret.key").exists()


def test_a_named_key_file_that_is_missing_is_not_made(config: Config, tmp_path: Path) -> None:
    config = replace(config, key_file=tmp_path / "missing")
    with pytest.raises(KeyUnusable, match="SUBMON_KEY_FILE"):
        migrate(config)
    assert not (tmp_path / "missing").exists()
    assert not (config.folder / "secret.key").exists()


def test_the_key_file_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SUBMON_CONFIG", str(tmp_path))
    for value in (None, ""):
        if value is None:
            monkeypatch.delenv("SUBMON_KEY_FILE", raising=False)
        else:
            monkeypatch.setenv("SUBMON_KEY_FILE", value)
        assert load_config().key_file is None
        assert load_config().key_path == tmp_path / "secret.key"
    monkeypatch.setenv("SUBMON_KEY_FILE", "/run/secrets/submon")
    assert load_config().key_path == Path("/run/secrets/submon")


def test_no_file_but_the_key_has_the_key_and_none_has_the_token(
    home: Home, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    config = config_in(tmp_path)
    home.connect()
    home.add()
    home.scan()
    read_server(home)
    home.ask("GET", "/servers/1/libraries")
    home.ask("PUT", "/servers/1", home.server(token=""))
    backup(config.database, config.backups)
    names = {path.name for path in config.folder.rglob("*")}
    assert {"submon.db", "submon.db-wal"} < names
    assert (config.folder / "submon.db-wal").stat().st_size > 0
    assert len(list(config.backups.iterdir())) == 1
    assert holding(config.folder, TOKEN.encode()) == set()
    key = read_key(config)
    assert holding(config.folder, key) == {"secret.key"}
    seen = "\n".join([caplog.text, *home.answers, *os.environ.values()])
    for secret in (key, TOKEN.encode()):
        assert not any(form.decode("latin-1") in seen for form in (*forms(secret), repr(secret).encode()))


def test_what_was_found_does_not_show_its_token(home: Home) -> None:
    info = server_routes.ServerInfo(id="1", name="Home")
    found = server_routes.Found(home.fake.kind, "http://nas", TOKEN, info)  # type: ignore[arg-type]
    assert TOKEN not in repr(found)


def lose_the_key(config: Config) -> None:
    (config.folder / "secret.key").unlink()


def take_another_key(config: Config) -> None:
    (config.folder / "secret.key").write_bytes(KEY)


def damage_the_token(config: Config) -> None:
    stored = raw_token(config)
    put_raw(config, stored[:-1] + bytes([stored[-1] ^ 1]))


def put_plain_text(config: Config) -> None:
    put_raw(config, TOKEN)


@pytest.mark.parametrize("harm", [lose_the_key, take_another_key, damage_the_token, put_plain_text])
def test_a_token_that_cannot_be_read_is_repaired_by_a_new_one(
    tmp_path: Path, harm: Callable[[Config], None]
) -> None:
    config = config_in(tmp_path)
    with at_home(tmp_path) as home:
        home.connect()
        home.add()
        home.scan()
        read_server(home)
        titles = home.get("/titles")
        assert titles["total"] == len(titles["items"]) > 0
        cookies, fake = home.client.cookies, home.fake

        harm(config)
        with browser(create_app(config, worker=False)) as client:
            service_of(client).wait(20)
            client.cookies = cookies
            after = Home(client, fake, home.media)
            fake.asked.clear()

            def server() -> Any:
                [item] = after.get("/servers")["items"]
                return item

            assert (server()["token_stored"], server()["problem"]) == (False, "refused")
            assert "Sign in again" in server()["problem_message"]
            read_server(after)
            assert server()["problem"] == "refused"
            assert "Sign in again" in after.refused("GET", "/servers/1/libraries", None, 424, "refused")
            after.refused("POST", "/servers/test", after.server(token=""), 422, "token_needed")
            after.refused("PUT", "/servers/1", after.server(token=""), 422, "token_needed")
            assert fake.asked == []
            assert after.get("/titles") == titles

            after.ask("PUT", "/servers/1", after.server())
            assert (server()["token_stored"], server()["problem"]) == (True, None)
            assert server()["roots_to_link"] == []
            read_server(after)
            assert server()["problem"] is None
            assert after.get("/titles") == titles
            if harm is not put_plain_text:
                assert holding(config.folder, TOKEN.encode()) == set()
            assert isinstance(raw_token(config), bytes)
            assert not any(TOKEN in text for text in after.answers)


def test_a_key_that_comes_back_opens_the_token_again(config: Config) -> None:
    key = config.folder / "secret.key"
    with opened(config.folder) as sessions:
        add_root(sessions, config.folder)
    old = key.read_bytes()
    for content, token in ((KEY, None), (old, "token")):
        key.write_bytes(content)
        with opened(config.folder) as sessions, sessions() as db:
            assert db.scalars(select(MediaServer.token)).one() == token


def test_what_the_worker_found_with_a_lost_token_does_not_hide_a_new_one(
    home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.connect()
    put_raw(config_in(tmp_path), b"damaged")
    open_stored = supervisor.open_stored

    def replaced(*args: Any, **options: Any) -> Any:
        with sessions_of(home.client).begin() as db:
            db.execute(update(MediaServer).values(token=OTHER_TOKEN))
        return open_stored(*args, **options)

    monkeypatch.setattr(supervisor, "open_stored", replaced)
    read_server(home)
    [server] = home.get("/servers")["items"]
    assert (server["token_stored"], server["problem"]) == (True, None)


def test_the_same_token_stored_again_is_the_same_connection(home: Home, tmp_path: Path) -> None:
    config = config_in(tmp_path)
    home.connect()
    first = raw_token(config)

    def store_again(asked: Any, answer: Any) -> Any:
        with sessions_of(home.client).begin() as db:
            db.execute(update(MediaServer).values(token=TOKEN))
        return {}

    home.fake.change = store_again
    home.refused("GET", "/servers/1/libraries", None, 424, "wrong_server")
    assert raw_token(config) != first
    assert home.get("/servers")["items"][0]["problem"] == "wrong_server"
    with sessions_of(home.client).begin() as db:
        db.execute(update(MediaServer).values(problem=None, problem_code=None))
    read_server(home)
    assert home.get("/servers")["items"][0]["problem"] == "wrong_server"


def test_the_backup_command_says_that_the_key_is_not_in_it(
    config: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SUBMON_CONFIG", str(config.folder))
    monkeypatch.delenv("SUBMON_KEY_FILE", raising=False)
    migrate(config)
    assert cli.main(["backup"]) == 0
    shown = capsys.readouterr()
    [saved] = config.backups.iterdir()
    # A script may take the path from the output.
    assert shown.out == f"{saved}\n"
    [line] = shown.err.splitlines()
    assert str(config.folder / "secret.key") in line
    assert "sign in" in line


def test_a_new_password_needs_no_key(
    config: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SUBMON_CONFIG", str(config.folder))
    monkeypatch.setenv("SUBMON_KEY_FILE", str(config.folder / "missing"))
    migrate(config)
    assert cli.main(["reset-password"]) == 1
    assert "No password is set yet" in capsys.readouterr().err
