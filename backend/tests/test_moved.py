"""A text whose times the owner moves by hand, for a download and for a file that is there."""

import hashlib
import re
from collections.abc import Callable
from time import monotonic
from typing import Any

import pytest

from api import service_of, sessions_of
from gen.subtitles import to_ass, to_srt
from shelf import NAME, SWEDISH, UNSURE, Shelf
from submon.db.models import Actor, Event, EventKind
from submon.downloads import checks as checks_module
from submon.language import Line, shown_lines
from submon.sync.cues import can_be_moved, move, moved_by
from submon.sync.service import SyncResult
from test_clips import replaced
from test_timing_checks import (
    EARLY,
    FITS,
    SRT,
    change,
    check,
    checks,
    likely,
    put,
    scan,
    subtitle,
    visible,
)

type Say = Callable[[SyncResult], None]

VTT = (
    "WEBVTT\n\nNOTE at 00:01.000\n\n"
    "00:05.000 --> 00:07.500 line:0\n<v Bob>Hej <00:06.000>du &amp; <c.x>ni</c>\n\n"
    "01:00:08.000 --> 01:00:09.000\nHejdå\n"
)
FORMATS = {
    "srt": FITS,
    "windows-1252": to_srt(SWEDISH).encode("windows-1252"),
    "bom": b"\xef\xbb\xbf" + FITS,
    "vtt": VTT.encode(),
    "ass": to_ass(SWEDISH).encode(),
    "utf-16": to_srt(SWEDISH).encode("utf-16"),
}


def without_digits(content: bytes) -> bytes:
    return re.sub(rb"\d", b"", content)


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


@pytest.mark.parametrize("kind", ["srt", "windows-1252", "bom", "vtt", "ass"])
def test_only_the_times_change(kind: str) -> None:
    content = FORMATS[kind]
    if kind == "vtt":
        # Hours can be left out there, and are written then.
        content = re.sub(rb"(?<![\d:])(?=00:0[567])", b"00:", content)
    now = moved_by(content, 1.3)
    assert now != content
    assert without_digits(now) == without_digits(content)
    assert moved_by(content, 0) is content


def test_words_with_times_move_along() -> None:
    now = moved_by(VTT.encode(), 1.3).decode()
    assert "00:00:06.300 --> 00:00:08.800 line:0\n<v Bob>Hej <00:00:07.300>du" in now
    assert "NOTE at 00:01.000" in now


def test_utf16_becomes_utf8_with_the_same_lines() -> None:
    now = moved_by(FORMATS["utf-16"], 1.3)
    assert [line.text for line in shown_lines(now)] == [line.text for line in shown_lines(FITS)]
    now.decode()


def test_nothing_begins_before_the_start() -> None:
    assert move((1.0, 3.0), 1.0, -2) == (0.0, 1.0)
    assert move((0.5, 1.0), 1.0, -2) == (0.0, 0.0)


@pytest.mark.parametrize("seconds", [-3.4, 0.1, 600])
@pytest.mark.parametrize("kind", FORMATS)
def test_what_is_shown_is_what_is_saved(kind: str, seconds: float) -> None:
    before, after = shown_lines(FORMATS[kind]), shown_lines(moved_by(FORMATS[kind], seconds))
    assert before
    assert [line.text for line in after] == [line.text for line in before]
    for old, new in zip(before, after, strict=True):
        assert (new.start, new.end) == pytest.approx(move((old.start, old.end), 1.0, seconds), abs=0.0101)


def one(text: str) -> list[str]:
    return [line.text for line in shown_lines(f"1\n00:00:01,000 --> 00:00:03,000\n{text}\n".encode())]


def test_shown_as_plain_text() -> None:
    assert one(r"<i>Hej</i> {\an8}du &amp; <v Bob>ni</v>") == ["Hej du & ni"]
    assert one("[dörren slår]\nBOB: Hej") == ["[dörren slår]\nBOB: Hej"]
    assert "<" not in one("a <img src=x onerror=alert(1)> b")[0]
    [line] = shown_lines(VTT.encode())[:1]
    assert line == Line(5.0, 7.5, "Hej du & ni")


def test_drawings_and_comments_are_no_lines() -> None:
    drawing = "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\\p1}m 0 0 l 1 1{\\p0}\n"
    comment = "Comment: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,no\n"
    before = to_ass(SWEDISH)
    assert shown_lines((before + drawing + comment).encode()) == shown_lines(before.encode())


def test_unclosed_tags_take_no_time() -> None:
    begun = monotonic()
    shown_lines(b"1\n00:00:01,000 --> 00:00:03,000\n" + b"<" * 4_900_000)
    assert monotonic() - begun < 2


def answer(shelf: Shelf, id: int, **body: Any) -> Any:
    shelf.ask("POST", f"/downloads/{id}/answer", body)
    return shelf.work()


def test_a_moved_download_is_saved_that_way(shelf: Shelf, quick: Say) -> None:
    quick(UNSURE)
    id = shelf.fetch()["id"]
    text = shelf.get(f"/downloads/{id}/text")
    assert (text["corrected"], text["check_id"], text["sha256"]) == (None, None, digest(FITS))
    assert text["found"][0] == vars(shown_lines(FITS)[0])
    saved = answer(shelf, id, answer="save", shift=1.3)
    assert (saved["state"], saved["timing"]["moved"]) == ("saved", 1.3)
    assert list(shelf.beside.values()) == [moved_by(FITS, 1.3)]
    with sessions_of(shelf.client)() as db:
        [event] = db.query(Event).filter(Event.kind == EventKind.SUBTITLE_SAVED)
        assert event.detail["moved"] == 1.3
    shelf.refused("GET", f"/downloads/{id}/text", None, 409, "nothing_asked")
    shelf.ask("POST", f"/downloads/{id}/undo")
    assert shelf.beside == {}


def test_the_correction_can_be_moved_too(shelf: Shelf, quick: Say) -> None:
    quick(likely(EARLY))
    id = shelf.fetch()["id"]
    text = shelf.get(f"/downloads/{id}/text")
    assert text["corrected"] == [vars(line) for line in shown_lines(EARLY)]
    saved = answer(shelf, id, answer="save_corrected", shift=-0.4)
    assert (saved["timing"]["moved"], saved["timing"]["suggestion"]["is_used"]) == (-0.4, True)
    assert list(shelf.beside.values()) == [moved_by(EARLY, -0.4)]


@pytest.mark.parametrize(
    "body",
    [
        '{"answer":"save","shift":600.1}',
        '{"answer":"save","shift":-600.1}',
        '{"answer":"save","shift":NaN}',
        '{"answer":"save","shift":1e999}',
        '{"answer":"discard","shift":1}',
    ],
)
def test_a_shift_that_means_nothing_is_refused(shelf: Shelf, quick: Say, body: str) -> None:
    quick(UNSURE)
    id = shelf.fetch()["id"]
    reply = shelf.client.post(
        f"/api/v1/downloads/{id}/answer", content=body, headers={"Content-Type": "application/json"}
    )
    assert reply.status_code == 422
    assert shelf.work()["state"] == "asking"


def test_answered_meanwhile(shelf: Shelf, quick: Say) -> None:
    quick(UNSURE)
    id = shelf.fetch()["id"]
    shelf.answer(id, "discard")
    body = {"answer": "save", "shift": 1.3}
    shelf.refused("POST", f"/downloads/{id}/answer", body, 409, "nothing_asked")
    shelf.work()
    assert shelf.beside == {}


def text_of(shelf: Shelf, id: int) -> Any:
    return shelf.get(f"/files/{shelf.file}/subtitles/{id}/text")


def moving(shelf: Shelf, id: int, shift: float, *, uses_check: bool = False) -> tuple[str, dict[str, Any]]:
    text = text_of(shelf, id)
    body = {
        "shift": shift,
        "sha256": text["sha256"],
        "video_version": text["video_version"],
        "check_id": text["check_id"] if uses_check else None,
    }
    return f"/files/{shelf.file}/subtitles/{id}/move", body


def test_a_subtitle_beside_is_moved_and_put_back(shelf: Shelf, quick: Say) -> None:
    id = put(shelf)
    assert text_of(shelf, id)["found"] == [vars(line) for line in shown_lines(EARLY)]
    done = shelf.ask("POST", *moving(shelf, id, 3.0))
    assert (done["state"], done["can_undo"], done["timing"]["moved"]) == ("corrected", True, 3.0)
    assert done["timing"]["verdict"] == "not_checked"
    assert visible(shelf) == {SRT: moved_by(EARLY, 3.0)}
    [kept] = [name for name in shelf.beside if name.startswith(".")]
    assert shelf.beside[kept] == EARLY
    with sessions_of(shelf.client)() as db:
        [event] = db.query(Event).filter(Event.kind == EventKind.SUBTITLE_RETIMED)
        assert (event.actor, event.detail["moved"]) == (Actor.OWNER, 3.0)
    # Known without a scan, so that it can be moved again.
    second = shelf.ask("POST", *moving(shelf, id, 0.5))
    assert visible(shelf) == {SRT: moved_by(EARLY, 3.5)}
    change(shelf, "undo", second["id"])
    assert visible(shelf) == {SRT: moved_by(EARLY, 3.0)}
    change(shelf, "undo", done["id"])
    assert shelf.beside == {SRT: EARLY}


def test_the_correction_of_a_check_is_used_as_it_is_or_moved(shelf: Shelf, quick: Say) -> None:
    quick(likely(FITS))
    id = put(shelf)
    known = check(shelf, id)
    text = text_of(shelf, id)
    assert (text["check_id"], text["corrected"]) == (known["id"], [vars(line) for line in shown_lines(FITS)])
    done = shelf.ask("POST", *moving(shelf, id, 0, uses_check=True))
    assert done["timing"]["suggestion"]["is_used"]
    assert visible(shelf) == {SRT: FITS}
    change(shelf, "undo", done["id"])
    check(shelf, id)
    shelf.ask("POST", *moving(shelf, id, -0.4, uses_check=True))
    assert visible(shelf) == {SRT: moved_by(FITS, -0.4)}


def test_one_that_submon_saved_is_moved_and_both_are_undone(shelf: Shelf, quick: Say) -> None:
    download = shelf.fetch()
    [name] = shelf.beside
    moved = shelf.ask("POST", *moving(shelf, subtitle(shelf, name), 1.3))
    assert visible(shelf) == {name: moved_by(FITS, 1.3)}
    shelf.refused("POST", f"/downloads/{download['id']}/undo", None, 409, "changed_since")
    change(shelf, "undo", moved["id"])
    shelf.ask("POST", f"/downloads/{download['id']}/undo")
    assert shelf.beside == {}


def test_nothing_was_moved(shelf: Shelf, quick: Say) -> None:
    path, body = moving(shelf, put(shelf), 0)
    shelf.refused("POST", path, body, 409, "nothing_to_correct")
    assert (shelf.beside, checks(shelf)) == ({SRT: EARLY}, [])


def test_it_was_changed_since_the_page_showed_it(shelf: Shelf, quick: Say) -> None:
    id = put(shelf)
    path, body = moving(shelf, id, 3.0)
    (shelf.folder / SRT).write_bytes(FITS)
    shelf.refused("POST", path, body, 409, "changed_since")
    scan(shelf)
    shelf.refused("POST", path, body, 409, "changed_since")
    assert (shelf.beside, checks(shelf)) == ({SRT: FITS}, [])


def test_it_changes_between_the_look_and_the_save(
    shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, body = moving(shelf, put(shelf), 3.0)
    look = checks_module.read_beside

    def then_changed(*args: Any) -> bytes:
        content = look(*args)
        (shelf.folder / SRT).write_bytes(FITS)
        return content

    monkeypatch.setattr(checks_module, "read_beside", then_changed)
    shelf.refused("POST", path, body, 409, "changed_since")
    assert (shelf.beside, checks(shelf)) == ({SRT: FITS}, [])


def test_a_check_of_other_files_is_not_used(shelf: Shelf, quick: Say) -> None:
    quick(likely(FITS))
    id, other = put(shelf), put(shelf, EARLY + b"\n", f"{NAME}.es.srt")
    known = check(shelf, other)["id"]
    path, body = moving(shelf, id, 1.0)
    shelf.refused("POST", path, body | {"check_id": known}, 404, "not_found")
    assert visible(shelf)[SRT] == EARLY


def test_a_refused_move_leaves_the_check_that_was_there(shelf: Shelf, quick: Say) -> None:
    quick(likely(FITS))
    id = put(shelf)
    known = check(shelf, id)["id"]
    path, body = moving(shelf, id, 1.0)
    shelf.change_root(allowed_place=None)
    shelf.refused("POST", path, body, 409, "not_allowed")
    assert [(each["id"], each["state"]) for each in checks(shelf)] == [(known, "done")]
    assert shelf.beside == {SRT: EARLY}


def test_a_folder_that_does_not_take_it(shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch) -> None:
    downloads = service_of(shelf.client).downloads
    id = put(shelf)
    path, body = moving(shelf, id, 1.0)

    def replace(*args: Any) -> str:
        args[-1]("0" * 32)
        return "folder_not_writable"

    monkeypatch.setattr(downloads._files, "replace", replace)
    monkeypatch.setattr(downloads._files, "outcome", lambda *_: "failed")
    shelf.refused("POST", path, body, 409, "folder_not_writable")
    assert checks(shelf) == []


def test_a_crash_before_the_change_leaves_nothing(
    shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch
) -> None:
    quick(likely(FITS))
    downloads = service_of(shelf.client).downloads
    id = put(shelf)
    known = check(shelf, id)["id"]
    path, body = moving(shelf, id, 1.0)

    class Crash(BaseException):
        pass

    def crash(*args: Any) -> None:
        args[-1]("0" * 32)
        raise Crash

    replace = downloads._files.replace
    monkeypatch.setattr(downloads._files, "replace", crash)
    with pytest.raises(Crash):
        downloads.checks.move(shelf.file, id, **body)
    monkeypatch.setattr(downloads._files, "replace", replace)
    assert [each["state"] for each in checks(shelf)] == ["correcting"]
    downloads.recover()
    assert [each["id"] for each in checks(shelf)] == [known]
    shelf.ask("POST", path, body)


def test_no_check_is_told_while_a_disk_holds_the_move_up(
    shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch
) -> None:
    quick(likely(FITS))
    files = service_of(shelf.client).downloads._files
    id = put(shelf)
    known = check(shelf, id)["id"]
    seen: list[Any] = []
    replace = files.replace

    def slow(*args: Any) -> Any:
        seen.append(checks(shelf))
        return replace(*args)

    monkeypatch.setattr(files, "replace", slow)
    shelf.ask("POST", *moving(shelf, id, 1.0))
    assert [each["id"] for each in seen[0]] == [known]


@pytest.mark.parametrize("uses_check", [True, False])
def test_the_video_was_replaced_since_the_page_showed_it(shelf: Shelf, quick: Say, uses_check: bool) -> None:
    quick(likely(FITS))
    id = put(shelf)
    check(shelf, id)
    path, body = moving(shelf, id, 1.0, uses_check=uses_check)
    replaced(shelf)
    scan(shelf)
    shelf.refused("POST", path, body, 409, "video_changed")
    if body["check_id"]:
        now = body | {"video_version": text_of(shelf, id)["video_version"]}
        shelf.refused("POST", path, now, 409, "video_changed")
    assert shelf.beside == {SRT: EARLY}


def test_a_disk_that_is_away_is_not_a_changed_file(shelf: Shelf, quick: Say) -> None:
    id = put(shelf)
    path, body = moving(shelf, id, 1.0)
    root = shelf.folder.parent
    away = root.with_name("away")
    root.rename(away)
    try:
        shelf.refused("POST", path, body, 409, "folder_away")
        shelf.refused("GET", f"/files/{shelf.file}/subtitles/{id}/text", None, 409, "folder_away")
    finally:
        away.rename(root)


FRAMES = b"{1}{1}25\n{25}{75}Hej\n{100}{150}Hallo\n"
ARROWS = b"".join(
    b"%d\n00:00:0%d,000 %s 00:00:0%d,500\nHej\n\n" % (n, n, arrow, n)
    for n, arrow in enumerate((b"-->", b"-- >", b"->", b"-->"), 1)
)
HUGE, LARGE = (b"1\n" + b"9" * digits + b":00:01,000 --> 00:00:03,000\nHej\n" for digits in (400, 303))


@pytest.mark.parametrize("content", [FRAMES, ARROWS, HUGE, LARGE, b"WEBVTT\n\n"])
def test_times_that_cannot_be_changed(shelf: Shelf, quick: Say, content: bytes) -> None:
    assert not can_be_moved(content)
    id = put(shelf, content)
    assert text_of(shelf, id)["can_move"] is False
    for shift in (1.0, 0.01):
        shelf.refused("POST", *moving(shelf, id, shift), 409, "cannot_be_moved")
    assert shelf.beside == {SRT: content}


def test_a_character_by_a_number_without_end() -> None:
    number = "&#" + "1" * 4400 + ";"
    assert one(f"Hej {number}") == [f"Hej {number}"]
