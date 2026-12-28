"""What the page of a title needs to know of checks of the timing."""

from collections.abc import Callable
from typing import Any

import pytest

from api import service_of
from shelf import NAME, Shelf
from submon.sync.service import SyncResult
from test_timing_checks import EARLY, FITS, SRT, ask, change, check, checks, corrected, put, scan

type Say = Callable[[SyncResult], None]


def listed(shelf: Shelf) -> list[Any]:
    """Not through `get`, as only the page of a title may tell where the library folder is."""
    [title] = shelf.client.get("/api/v1/titles").json()["items"]
    [file] = shelf.client.get(f"/api/v1/titles/{title['id']}").json()["files"]
    return list(file["subtitles"])


def test_each_answer_names_the_file(shelf: Shelf, quick: Say) -> None:
    quick(corrected(FITS))
    path = f"{NAME}/{SRT}"
    id = put(shelf)
    assert ask(shelf, id)["path"] == path
    done = check(shelf, id)
    assert done["path"] == path
    for what in ("cancel", "correct", "undo"):
        assert change(shelf, what, done["id"])["path"] == path


@pytest.mark.parametrize(
    ("outcome", "state", "error"),
    [("open", "correcting", None), ("given_up", "failed", "unfinished_changes")],
)
def test_a_correction_that_was_cut_off_is_told_while_the_subtitle_is_gone(
    shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch, outcome: str, state: str, error: str | None
) -> None:
    quick(corrected(FITS))
    id = check(shelf, put(shelf))["id"]
    downloads = service_of(shelf.client).downloads

    def replace(*args: Any) -> str:
        args[-1]("0" * 32)
        (shelf.folder / SRT).unlink()
        return "folder_not_writable"

    monkeypatch.setattr(downloads._files, "replace", replace)
    monkeypatch.setattr(downloads._files, "outcome", lambda *_: outcome)
    shelf.refused("POST", f"/timing-checks/{id}/correct", None, 409, "folder_not_writable")
    scan(shelf)
    downloads.work_off()
    assert listed(shelf) == []
    [told] = checks(shelf)
    assert (told["path"], told["state"], told["error"]) == (f"{NAME}/{SRT}", state, error)


def test_after_a_correction_the_language_is_the_one_it_had_until_it_is_read_again(
    shelf: Shelf, quick: Say
) -> None:
    quick(corrected(FITS))
    done = check(shelf, put(shelf, EARLY, f"{NAME}.srt"))
    [before] = listed(shelf)
    assert (before["state"], before["language"], before["language_before"]) == ("done", "sv", None)
    change(shelf, "correct", done["id"])
    [now] = listed(shelf)
    assert (now["state"], now["language"], now["reason"]) == ("pending", None, "pending")
    assert (now["language_before"], now["detected"]) == ("sv", None)
    shelf.settle()
    [then] = listed(shelf)
    assert (then["state"], then["language"], then["language_before"]) == ("done", "sv", None)


def test_the_undo_of_a_download_that_was_corrected_says_what_to_undo_first(shelf: Shelf, quick: Say) -> None:
    shelf.site.content = EARLY
    download = shelf.fetch()
    shelf.settle()
    quick(corrected(FITS))
    [subtitle] = listed(shelf)
    change(shelf, "correct", check(shelf, subtitle["id"])["id"])
    said = shelf.refused("POST", f"/downloads/{download['id']}/undo", None, 409, "changed_since")
    assert "undo the correction first" in said
