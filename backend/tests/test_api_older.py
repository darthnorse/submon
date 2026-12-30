"""What the pages are told of the subtitles for videos that were there before."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from api import sessions_of
from library_db import add_root
from shelf import UNSURE, Shelf
from submon.db.models import Batch, BatchItem, Health, ItemState, MediaFile, Root
from submon.downloads import older
from submon.downloads.standing import standing_batch
from submon.providers.base import FailureKind, ProviderFailure, Quota
from test_automatic import later, offer, say, work
from test_older import another, on, root_id, switch

__all__ = ["on", "say"]


def batches(shelf: Shelf) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = shelf.get("/batches")["items"]
    return items


def the_older(shelf: Shelf) -> dict[str, Any]:
    return next(each for each in batches(shelf) if each["is_older"])


def test_both_lists_of_each_folder_stand_together(shelf: Shelf, tmp_path: Any) -> None:
    switch(shelf, name="Films")
    sessions = sessions_of(shelf.client)
    second = add_root(sessions, tmp_path / "anime")
    with sessions.begin() as db:
        for root in (root_id(shelf), second):
            for is_older in (True, False):
                standing_batch(db, root, older=is_older)
        now = datetime.now(UTC)
        db.execute(update(Root).where(Root.id == second).values(name="Anime", automatic_since=now))
    listed = [(each["name"], each["is_older"], each["goes_on"]) for each in batches(shelf)]
    assert listed == [
        ("Anime", False, True),
        ("Anime", True, False),
        ("Films", False, True),
        ("Films", True, True),
    ]


def test_what_is_left_grows_less(shelf: Shelf) -> None:
    for n in range(2):
        another(shelf, f"Film {n}", 20 + n)
    assert the_older(shelf)["left"] == 3
    offer(shelf)
    work(shelf)
    assert (the_older(shelf)["left"], the_older(shelf)["counts"]["later"]) == (0, 3)


def test_what_waits_untried_is_left_as_well(shelf: Shelf) -> None:
    for n in range(2):
        another(shelf, f"Film {n}", 20 + n)
    shelf.site.allowance = Quota(60, 1000, datetime.now(UTC) + timedelta(hours=5))
    work(shelf)
    told = the_older(shelf)
    assert (told["counts"]["waiting"], told["left"], told["held_by"]) == (1, 3, "reserve")


@pytest.mark.parametrize("kind", [FailureKind.TRANSIENT, FailureKind.PERMANENT])
def test_what_could_not_be_looked_for_yet_is_left_as_well(shelf: Shelf, kind: FailureKind) -> None:
    shelf.site.failure = ProviderFailure(kind, "no")
    work(shelf)
    told = the_older(shelf)
    assert (told["counts"]["later"], told["left"]) == (0, 1)
    [item] = shelf.get(f"/batches/{told['id']}/items")["items"]
    assert (item["outcome"], item["error"]) == ("waiting", kind.value)
    assert item["next_try"] is not None


def test_switched_off_what_could_not_be_looked_for_is_listed_as_not_found(shelf: Shelf) -> None:
    shelf.site.failure = ProviderFailure(FailureKind.PERMANENT, "no")
    work(shelf)
    switch(shelf, older=False)
    told = the_older(shelf)
    assert (told["counts"]["waiting"], told["counts"]["later"]) == (0, 1)
    assert shelf.get(f"/batches/{told['id']}/items", show="later")["total"] == 1


def test_a_hold_that_is_over_is_not_told_while_nothing_is_due(shelf: Shelf) -> None:
    shelf.site.failure = ProviderFailure(FailureKind.TRANSIENT, "no")
    work(shelf)
    over = datetime.now(UTC) - timedelta(minutes=1)
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(Batch).where(Batch.is_older).values(held_by="transient", retry_at=over))
    told = the_older(shelf)
    assert (told["left"], told["held_by"], told["retry_at"]) == (1, None, None)


def test_one_that_was_undone_is_not_left(shelf: Shelf) -> None:
    work(shelf)
    batch = the_older(shelf)
    saved = shelf.get(f"/batches/{batch['id']}/items")["items"][0]["download"]["id"]
    shelf.ask("POST", f"/downloads/{saved}/undo")
    shelf.settle()
    switch(shelf, older=False)
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(BatchItem).values(state=ItemState.SKIPPED, download_id=None))
    switch(shelf, older=True)
    assert the_older(shelf)["left"] == 0


def test_nothing_is_counted_while_the_disk_is_away(shelf: Shelf) -> None:
    """What the videos lack is not known then, which must not look as if they lacked nothing."""
    shelf.change_root(health=Health.UNAVAILABLE)
    told = the_older(shelf)
    assert (told["goes_on"], told["left"], told["days_left"]) == (True, None, None)
    assert switch(shelf, name="Films")["older_lacking"] is None


def test_switched_off_it_tells_no_numbers_and_keeps_its_questions(shelf: Shelf, say: Any) -> None:
    say(UNSURE)
    offer(shelf, "a")
    work(shelf)
    later(shelf, 25)
    switch(shelf, older=False)
    told = the_older(shelf)
    assert (told["goes_on"], told["left"], told["days_left"]) == (False, None, None)
    assert told["counts"]["for_you"] == 1


@pytest.mark.parametrize(
    ("hours", "settled", "left", "days"),
    [
        (23, [1] * 20, 40, None),
        (48, [1] * 20, 40, 4),
        (240, [1] * 10 + [200] * 10, 40, 28),
        (48, [], 40, None),
        (48, [1] * 20, 0, None),
    ],
)
def test_how_long_it_takes(shelf: Shelf, hours: int, settled: list[int], left: int, days: int | None) -> None:
    now = datetime.now(UTC)
    with sessions_of(shelf.client).begin() as db:
        root = db.scalars(select(Root)).one()
        root.older_since = now - timedelta(hours=hours)
        batch = db.scalars(select(Batch).where(Batch.is_older)).one()
        file = db.scalars(select(MediaFile)).one()
        for n, ago in enumerate(settled):
            db.add(
                BatchItem(
                    batch_id=batch.id,
                    media_file_id=file.id,
                    language=f"x{n}",
                    file_version=file.version,
                    state=ItemState.WAITING if n % 2 else ItemState.TAKEN,
                    tries=n % 2,
                    first_try=now - timedelta(hours=ago),
                )
            )
        # It waits for a site that did not answer.
        db.add(
            BatchItem(
                batch_id=batch.id,
                media_file_id=file.id,
                language="yy",
                file_version=file.version,
                first_try=now,
                retry_at=now,
            )
        )
        db.flush()
        assert older.days_left(db, batch, root, left, now) == days
