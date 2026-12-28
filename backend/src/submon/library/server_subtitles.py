"""The subtitles that the media server lists and that may be only there."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session

from submon.db.engine import among
from submon.db.models import ServerSubtitle
from submon.kinds import OnServer
from submon.library.sidecars import mark_stale
from submon.names.tags import normalize, region_from_title
from submon.servers import base

_UNREADABLE_FOR = timedelta(days=1)


def store_listed(db: Session, listed: Mapping[int, Mapping[str, base.ServerSubtitle]]) -> None:
    """All that the server has for each of these videos, by `ref`. What was judged before stays so, unless
    the server says something else of it now."""
    stale: set[int] = set()
    gone: list[int] = []
    changed: list[dict[str, Any]] = []
    known: set[tuple[int, str]] = set()
    now = datetime.now(UTC)
    for row in db.scalars(select(ServerSubtitle).where(among(ServerSubtitle.media_file_id, listed))):
        given = listed[row.media_file_id].get(row.ref)
        if given is None:
            gone.append(row.id)
        else:
            known.add((row.media_file_id, row.ref))
            values = _described(given)
            again = (
                row.state is OnServer.UNREADABLE and row.judged_at and now - row.judged_at > _UNREADABLE_FOR
            )
            if not again and all(getattr(row, name) == value for name, value in values.items()):
                continue
            changed.append({"id": row.id, **values, **_unjudged(given)})
        stale.add(row.media_file_id)
    new = [
        {"media_file_id": file, "ref": ref, **_described(given), **_unjudged(given)}
        for file, subtitles in listed.items()
        for ref, given in subtitles.items()
        if (file, ref) not in known
    ]
    if gone:
        db.execute(delete(ServerSubtitle).where(among(ServerSubtitle.id, gone)))
    if changed:
        db.execute(update(ServerSubtitle), changed)
    if new:
        db.execute(insert(ServerSubtitle), new)
    mark_stale(db, stale | {row["media_file_id"] for row in new})


def _described(given: base.ServerSubtitle) -> dict[str, Any]:
    names = ("tag", "title", "form", "ending", "apart")
    return {name: getattr(given, name) for name in names}


def _unjudged(given: base.ServerSubtitle) -> dict[str, Any]:
    return {"language": stated_language(given), "state": OnServer.WAITING, "file_version": None}


def stated_language(subtitle: base.ServerSubtitle | ServerSubtitle) -> str | None:
    language = normalize(subtitle.tag) if subtitle.tag else None
    return language and region_from_title(language, subtitle.title)
