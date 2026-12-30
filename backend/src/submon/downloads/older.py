"""Videos that were there before SubMon was to get subtitles by itself, where the owner wants those too.

They are gone through one by one, the newest first, and only while nothing else is to be done.
"""

from collections.abc import Collection
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, exists, func, or_, select
from sqlalchemy.orm import Session

from submon.db.models import Batch, BatchItem, ItemState, MediaFile, MediaFileTitle, MediaTitle, Root
from submon.downloads.gaps import IS_GAP, with_profile
from submon.downloads.standing import is_read, standing_batch
from submon.kinds import MediaKind

_CAN_BE_SEARCHED = (
    select(MediaFileTitle.id)
    .join(MediaTitle, MediaTitle.id == MediaFileTitle.title_id)
    .where(
        MediaFileTitle.media_file_id == MediaFile.id,
        or_(MediaTitle.kind == MediaKind.MOVIE, MediaFileTitle.episode_id.is_not(None)),
    )
    .exists()
)
IS_OLDER = (
    *(is_read(), _CAN_BE_SEARCHED, MediaFile.automatic_version.is_distinct_from(MediaFile.version)),
    or_(
        *(Root.automatic_since.is_(None), MediaFile.version_changed_at.is_(None)),
        MediaFile.version_changed_at <= Root.automatic_since,
    ),
)
"""Every video while the switch for new ones is off, as it would be one when that is switched on."""


def lacking(db: Session, roots: Collection[int]) -> dict[int, int]:
    """For each library folder, how many older videos lack something."""
    counted = db.execute(
        _gaps(MediaFile.root_id, func.count(MediaFile.id.distinct()))
        .where(MediaFile.root_id.in_(roots))
        .group_by(MediaFile.root_id)
    )
    return dict.fromkeys(roots, 0) | dict(counted.tuples().all())


def switch_on(db: Session, root: Root) -> None:
    if root.older_since is None:
        root.older_since = datetime.now(UTC)
        standing_batch(db, root.id, older=True)


def switch_off(db: Session, root: Root) -> None:
    """Keeps what was tried, so that it goes on from there when it is switched on again."""
    root.older_since = None
    its = Batch.root_id == root.id, Batch.is_older
    untried = BatchItem.state == ItemState.WAITING, BatchItem.first_try.is_(None)
    db.execute(delete(BatchItem).where(BatchItem.batch_id.in_(select(Batch.id).where(*its)), *untried))
    db.execute(delete(Batch).where(*its, ~exists().where(BatchItem.batch_id == Batch.id)))


def _gaps(*columns: Any) -> Any:
    return with_profile(select(*columns)).join(Root, Root.id == MediaFile.root_id).where(*IS_GAP, *IS_OLDER)
