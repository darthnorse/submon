import errno
import os
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path, PurePosixPath

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from gen.library import make_library
from library_db import add_root, opened
from submon.db.models import Health, MediaFile, Root, shown
from submon.library import folders, roots
from submon.library.folders import suggest_folders, to_relative
from submon.library.roots import check_health, check_new_root

SERVER = "/data/movies"


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    with opened(tmp_path / "config") as factory:
        yield factory


def films(count: int) -> list[str]:
    return [f"Film {n:03}/Film {n:03}.mkv" for n in range(count)]


def on_server(names: list[str], folder: str = SERVER) -> list[str]:
    return [f"{folder}/{name}" for name in names]


def remember(
    sessions: sessionmaker[Session], root_id: int, names: list[str], *, missing: bool = False
) -> None:
    with sessions.begin() as db:
        for name in names:
            since = datetime.now(UTC) if missing else None
            raw = os.fsencode(name)
            db.add(MediaFile(root_id=root_id, raw_path=raw, size=1, mtime_ns=1, missing_since=since))


def health(sessions: sessionmaker[Session], root_id: int) -> tuple[Health, str | None]:
    with sessions.begin() as db:
        root = db.get_one(Root, root_id)
        found = check_health(db, root)
        assert root.health == found
        return found, root.health_detail


@pytest.mark.parametrize(
    ("folder", "file", "expected"),
    [
        ("/data/movies", "/data/movies/A/A.mkv", "A/A.mkv"),
        ("/data/movies/", "/data/movies/A.mkv", "A.mkv"),
        ("/", "/A/A.mkv", "A/A.mkv"),
        ("/data/movies", "/data/movies 2/A.mkv", None),
        ("/data/movies", "/data/movies", None),
        ("/data/movies", "/data/movies/../private/A.mkv", None),
        ("/data/movies", "/data/movies/a\\b.mkv", "a\\b.mkv"),
        ("D:\\Movies", "D:\\Movies\\A\\A.mkv", "A/A.mkv"),
        ("D:\\Movies\\", "d:\\movies\\A\\A.mkv", "A/A.mkv"),
        ("D:/Movies", "D:\\Movies\\A.mkv", "A.mkv"),
        ("D:\\Movies", "E:\\Movies\\A.mkv", None),
        ("D:\\Movies", "D:\\Movies\\..\\A.mkv", None),
        ("\\\\nas\\media\\films", "\\\\nas\\media\\films\\A\\A.mkv", "A/A.mkv"),
    ],
)
def test_to_relative(folder: str, file: str, expected: str | None) -> None:
    assert to_relative(folder, file) == (expected and PurePosixPath(expected))


def suggest_folder(server_folder: str, files: list[str], media: Path) -> Path | None:
    return dict(suggest_folders([(server_folder, files)], media))[0]


def test_suggest_folder(tmp_path: Path) -> None:
    media = tmp_path / "media"
    names = films(4)
    make_library(media / "disk" / "share" / "films", dict.fromkeys(names, b"x"))
    make_library(media / "tv", {"Show/Season 1/Show.mkv": b"x"})
    found = media / "disk" / "share" / "films"

    same = str(found)
    assert suggest_folder(same, on_server(names, same), tmp_path / "nothing") == found
    assert suggest_folder(SERVER, on_server(names), media) == found
    windows = [f"D:\\Movies\\{name.replace('/', '\\')}" for name in names]
    assert suggest_folder("D:\\Movies", windows, media) == found
    assert suggest_folder(SERVER, on_server(["Other/Other.mkv"]), media) is None
    assert suggest_folder(SERVER, [], media) is None
    assert suggest_folder(SERVER, on_server(names), tmp_path / "nothing") is None
    assert suggest_folder(SERVER, on_server(names), found) == found


def test_suggest_folder_prefers_the_folder_with_more_of_the_files(tmp_path: Path) -> None:
    make_library(tmp_path / "old", dict.fromkeys(films(3), b"x"))
    make_library(tmp_path / "new", dict.fromkeys(films(4), b"x"))
    assert suggest_folder(SERVER, on_server(films(4)), tmp_path) == tmp_path / "new"


def test_suggest_folder_with_two_equally_good_folders(tmp_path: Path) -> None:
    for name in ("one", "two"):
        make_library(tmp_path / name, dict.fromkeys(films(4), b"x"))
    assert suggest_folder(SERVER, on_server(films(4)), tmp_path) is None


def test_suggest_folder_looks_three_levels_deep_and_not_through_links(tmp_path: Path) -> None:
    media, elsewhere = tmp_path / "media", tmp_path / "elsewhere"
    make_library(media / "1/2/3/4", dict.fromkeys(films(4), b"x"))
    make_library(elsewhere, dict.fromkeys(films(4), b"x"))
    (media / "link").symlink_to(elsewhere)
    assert suggest_folder(SERVER, on_server(films(4)), media) is None


@pytest.fixture
def listed(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The folders that are read, in this order."""
    seen: list[Path] = []
    real = folders._list

    def read(folder: Path) -> tuple[set[str], list[Path]]:
        seen.append(folder)
        return real(folder)

    monkeypatch.setattr(folders, "_list", read)
    return seen


def test_suggestions_list_each_folder_once_and_stop_when_all_are_found(
    tmp_path: Path, listed: list[Path]
) -> None:
    asked = []
    for place in ("films", "deeper/more"):
        names = [f"{place[0]} {name}" for name in films(30)]
        make_library(tmp_path / place, dict.fromkeys(names, b"x"))
        asked.append((f"/data/{place}", on_server(names, f"/data/{place}")))
    # One film was removed since the server looked.
    (tmp_path / "films/f Film 003/Film 003.mkv").unlink()
    found = dict(suggest_folders([asked[0]] * 2, tmp_path))
    assert found == {0: tmp_path / "films", 1: tmp_path / "films"}
    assert sorted(listed) == [tmp_path, tmp_path / "deeper", tmp_path / "films"]
    listed.clear()
    assert dict(suggest_folders(asked, tmp_path)) == {0: tmp_path / "films", 1: tmp_path / "deeper/more"}
    assert len(listed) == len(set(listed)) == 3 + 30 + 1


def test_a_look_for_folders_ends_when_nobody_waits_for_it(tmp_path: Path, listed: list[Path]) -> None:
    make_library(tmp_path, dict.fromkeys(films(9), b"x"))
    asked = [(SERVER, on_server(["Other/Other.mkv"]))]
    assert list(suggest_folders(asked, tmp_path, stopped=lambda: len(listed) == 4)) == []
    assert len(listed) == 4


def test_refuses_missing_file_nested_and_duplicate_roots(tmp_path: Path) -> None:
    names = films(2)
    media = make_library(tmp_path / "media", dict.fromkeys([f"films/{name}" for name in names], b"x"))
    root = media / "films"
    (media / "tv").mkdir()
    (media / "link").symlink_to(root)
    (media / "inner-link").symlink_to(root / "Film 000")

    def problem(path: Path, *existing: Path) -> str | None:
        return check_new_root(path, existing, SERVER, on_server(names)).problem

    assert problem(root) is None
    assert problem(root, media / "tv", media / "gone") is None
    assert problem(media / "nothing") == "missing"
    assert problem(Path("films")) == "not_absolute"
    assert problem(root / names[0]) == "not_a_folder"
    assert problem(media / "tv") == "empty"
    assert problem(root, root) == "already_added"
    assert problem(media / "tv" / ".." / "films", root) == "already_added"
    assert problem(media / "link", root) == "already_added"
    assert problem(root, media / "link") == "already_added"
    assert problem(root / "Film 000", root) == "inside_another"
    assert problem(media / "inner-link", root) == "inside_another"
    assert problem(media, root) == "contains_another"
    assert not check_new_root(root, [root], SERVER, on_server(names)).ok


def test_refuses_the_same_folder_mounted_twice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_library(tmp_path / "films", dict.fromkeys(films(1), b"x"))
    (tmp_path / "mounted").symlink_to(root)
    # A second mount cannot be resolved to the first, which is how a link looks without this.
    monkeypatch.setattr(Path, "resolve", lambda path, strict=False: path)
    for path, expected in (("mounted", "already_added"), ("mounted/Film 000", "inside_another")):
        assert check_new_root(tmp_path / path, [root], SERVER, []).problem == expected


def test_unreadable_new_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(path: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(os, "scandir", refuse)
    assert check_new_root(tmp_path, [], SERVER, []).problem == "unreadable"


def test_confirmation_counts_sample_videos(tmp_path: Path) -> None:
    names = films(100)
    root = make_library(tmp_path / "films", dict.fromkeys(names[:50], b"x"))
    elsewhere = on_server(films(300), "/data/more")
    check = check_new_root(root, [], SERVER, elsewhere + on_server(names))
    assert (check.ok, check.problem, check.sampled, check.found) == (True, None, 40, 20)
    assert check.examples
    assert all(name in names[50:] for name in check.examples)

    (root / names[1]).unlink()
    (root / names[0]).unlink()
    check = check_new_root(root, [], SERVER, on_server(names))
    assert (check.ok, check.problem, check.found) == (False, "few_files_found", 19)

    check = check_new_root(root, [], SERVER, [])
    assert (check.ok, check.sampled, check.found) == (True, 0, 0)


def test_check_new_root_tries_no_write(tmp_path: Path) -> None:
    root = make_library(tmp_path / "films", dict.fromkeys(films(1), b"x"))
    before = root.stat().st_mtime_ns
    assert check_new_root(root, [], SERVER, []).writable is os.access(root, os.W_OK)
    assert root.stat().st_mtime_ns == before


def test_health_of_a_root_without_known_files(tmp_path: Path, sessions: sessionmaker[Session]) -> None:
    root = tmp_path / "films"
    root_id = add_root(sessions, root)
    assert health(sessions, root_id)[0] is Health.UNAVAILABLE
    root.mkdir()
    assert health(sessions, root_id)[0] is Health.EMPTY
    (root / "lost+found").mkdir()
    (root / ".DS_Store").touch()
    assert health(sessions, root_id)[0] is Health.EMPTY
    (root / "Film").mkdir()
    assert health(sessions, root_id) == (Health.OK, None)


def test_health_samples_the_whole_inventory(
    tmp_path: Path, sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    names = films(400)
    root = make_library(tmp_path / "films", dict.fromkeys(names, b"x"))
    root_id = add_root(sessions, root)
    remember(sessions, root_id, names)
    looked: list[str] = []
    lstat = os.lstat

    def watched(path: bytes) -> os.stat_result:
        looked.append(os.fsdecode(path))
        return lstat(path)

    with monkeypatch.context() as watching:
        watching.setattr(os, "lstat", watched)
        assert health(sessions, root_id)[0] is Health.OK
    places = [names.index(str(Path(path).relative_to(root))) for path in looked]
    assert len(places) == 40
    assert {later - earlier for earlier, later in pairwise(places)} == {10}


@pytest.mark.parametrize(("left", "expected"), [(5, Health.OK), (4, Health.UNRECOGNIZED)])
def test_health_of_a_small_root_checks_every_file(
    tmp_path: Path, sessions: sessionmaker[Session], left: int, expected: Health
) -> None:
    names = films(12)
    root = make_library(tmp_path / "films", dict.fromkeys([*names[:left], "Else/Else.mkv"], b"x"))
    root_id = add_root(sessions, root)
    remember(sessions, root_id, names[:10])
    remember(sessions, root_id, names[10:], missing=True)
    found, detail = health(sessions, root_id)
    assert found is expected
    assert (detail is None) == (expected is Health.OK)
    if detail:
        assert "4 of 10" in detail


def test_health_when_files_cannot_be_looked_at(
    tmp_path: Path, sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = make_library(tmp_path / "films", dict.fromkeys(films(10), b"x"))
    root_id = add_root(sessions, root)
    remember(sessions, root_id, films(10))
    lstat = os.lstat
    blocked = 6

    def refuse(path: bytes) -> os.stat_result:
        if int(os.fsdecode(path)[-7:-4]) < blocked:
            raise PermissionError(13, "Permission denied")
        return lstat(path)

    monkeypatch.setattr(os, "lstat", refuse)
    assert health(sessions, root_id)[0] is Health.OK
    blocked = 10
    assert health(sessions, root_id)[0] is Health.UNAVAILABLE


@pytest.mark.parametrize(
    ("code", "text"),
    [
        (errno.ENOENT, "The folder is not there. Is its disk or share mounted?"),
        (errno.EACCES, "SubMon may not read the folder. Check its permissions."),
        (errno.EPERM, "SubMon may not read the folder. Check its permissions."),
        (errno.ENOTDIR, "This is not a folder."),
        (errno.EIO, "The disk or share does not answer or gives errors."),
        (errno.ESTALE, "The disk or share does not answer or gives errors."),
        (errno.EHOSTDOWN, "The disk or share does not answer or gives errors."),
        (errno.EMFILE, "The folder cannot be read."),
    ],
)
def test_health_says_in_plain_words_why_a_folder_cannot_be_read(
    tmp_path: Path, sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, code: int, text: str
) -> None:
    root_id = add_root(sessions, tmp_path)

    def refuse(path: object) -> None:
        raise OSError(code, os.strerror(code), str(tmp_path))

    monkeypatch.setattr(os, "scandir", refuse)
    assert health(sessions, root_id) == (Health.UNAVAILABLE, text)


def test_shown_paths_are_valid_utf8(tmp_path: Path) -> None:
    assert shown(b"caf\xe9.mkv") == "caf\ufffd.mkv"
    root = make_library(tmp_path / "films", {"A.mkv": b"x"})
    check = check_new_root(root, [], SERVER, on_server([os.fsdecode(b"caf\xe9.mkv")]))
    assert check.examples == ("caf\ufffd.mkv",)


@pytest.mark.parametrize("before", [Health.OK, Health.UNAVAILABLE])
@pytest.mark.parametrize("meanwhile", [Health.OK, Health.UNAVAILABLE])
@pytest.mark.parametrize("found", [Health.OK, Health.UNAVAILABLE])
def test_health_that_changed_while_the_disk_was_looked_at(
    tmp_path: Path,
    sessions: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    before: Health,
    meanwhile: Health,
    found: Health,
) -> None:
    root_id = add_root(sessions, tmp_path)
    remember(sessions, root_id, films(1))
    with sessions.begin() as db:
        db.get_one(Root, root_id).health = before
    real = roots.health_of

    def look(raw_path: bytes, files: Callable[[], Sequence[bytes]]) -> tuple[Health, str | None]:
        real(raw_path, files)
        with sessions.begin() as other:
            row = other.get_one(Root, root_id)
            row.health, row.health_detail = meanwhile, "of the other"
            # As if the coverage was calculated for this health already.
            other.execute(update(MediaFile).values(coverage_stale=False))
        return found, "of this one"

    monkeypatch.setattr(roots, "health_of", look)
    assert health(sessions, root_id) == (found, "of this one")
    with sessions() as db:
        assert db.scalar(select(Root.health)) is found
        assert db.scalar(select(MediaFile.coverage_stale)) is (found is not meanwhile)
