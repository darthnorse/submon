"""Long lists, which are given in parts.

A part is asked for by its place and not by a cursor: a page can then begin anywhere in the list, and its
scroll bar and the number of each row are those of all of it. `at` makes up for what a place lacks: it finds a
row again that has moved because others came or went.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Query
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from submon.api.schemas import Id

_MOST = 200


@dataclass(frozen=True)
class Range:
    skip: int
    limit: int
    at: int | None
    before: int

    def start(self, total: int, place_of: Callable[[int], int | None]) -> int:
        """How many rows to leave out. Beyond the end it gives the last ones."""
        place = None if self.at is None else place_of(self.at)
        skip = self.skip if place is None else max(0, place - self.before)
        return skip if skip < total else max(0, total - self.limit)


def _range(
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=_MOST)] = 25,
    at: Annotated[
        Id | None, Query(description="A row of the list. While it is there, `skip` means nothing.")
    ] = None,
    before: Annotated[int, Query(ge=0, le=_MOST, description="How many rows before `at` to begin.")] = 0,
) -> Range:
    return Range(skip, limit, at, before)


Asked = Annotated[Range, Depends(_range)]


def place_in(
    db: Session, id: Any, order: Sequence[Any], *where: ColumnElement[bool]
) -> Callable[[int], int | None]:
    """Looks up the place of the row with an id in a list that has this order."""
    rows = select(id.label("id"), func.row_number().over(order_by=order).label("number")).where(*where)
    listed = rows.subquery().c

    def place_of(wanted: int) -> int | None:
        number = db.scalar(select(listed.number).where(listed.id == wanted))
        return None if number is None else number - 1

    return place_of
