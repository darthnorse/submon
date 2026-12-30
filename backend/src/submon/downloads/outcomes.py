"""What became of the gaps of a batch: some of it is in the item, and the rest in its download."""

from collections.abc import Mapping
from typing import Literal

from sqlalchemy import ColumnElement, String, and_, case, exists, literal, or_, select, type_coerce

from submon.db.models import Batch, BatchItem, Coverage, Download, DownloadState, ItemState, Root
from submon.kinds import CoverageStatus

type Outcome = Literal[
    "waiting", "later", "working", "asking", "saved", "undone", "refused", "failed",
    "nothing_found", "unsure", "settled", "skipped", "cancelled",
]  # fmt: skip
"""`later`: SubMon tries it again by itself, at a time of its own. While older videos are gone through, one is
`waiting` until its first try could be made, as it counts as left until then. `unsure`: something was found,
but only the owner can say whether it is right. `settled`: it was, and the video lacks the
language no longer."""
type Group = Literal["waiting", "later", "working", "for_you", "saved", "not_saved"]

GROUPS: Mapping[Group, tuple[Outcome, ...]] = {
    "waiting": ("waiting",),
    "later": ("later",),
    "working": ("working",),
    "for_you": ("asking", "unsure"),
    "saved": ("saved",),
    "not_saved": (
        *("undone", "refused", "failed"),
        *("nothing_found", "settled", "skipped", "cancelled"),
    ),
}

_still_lacked = exists().where(
    Coverage.media_file_id == BatchItem.media_file_id,
    Coverage.language == BatchItem.language,
    Coverage.status == CoverageStatus.MISSING,
)
_goes_on_with_older = (
    select(Batch.id).join(Root, Root.id == Batch.root_id).where(Batch.is_older, Root.older_since.is_not(None))
)
_TELLING = (
    DownloadState.ASKING,
    DownloadState.SAVED,
    DownloadState.UNDONE,
    DownloadState.REFUSED,
    DownloadState.FAILED,
)

ITS_DOWNLOAD = or_(
    Download.id == BatchItem.download_id,
    and_(
        BatchItem.download_id.is_(None),
        *(Download.batch_item_id == BatchItem.id, Download.state == DownloadState.ASKING),
    ),
)
"""The one that it is about now. A gap that SubMon goes on trying by itself has only that with a question."""

OUTCOME: ColumnElement[str] = case(
    (and_(BatchItem.download_id.is_(None), Download.id.is_not(None)), literal("asking")),
    (
        BatchItem.state == ItemState.TAKEN,
        case((Download.state.in_(_TELLING), type_coerce(Download.state, String)), else_=literal("working")),
    ),
    (and_(BatchItem.state == ItemState.UNSURE, ~_still_lacked), literal("settled")),
    (
        and_(
            *(BatchItem.state == ItemState.WAITING, BatchItem.retry_at.is_not(None)),
            BatchItem.file_version.is_not(None),
            or_(BatchItem.tries > 0, BatchItem.batch_id.not_in(_goes_on_with_older)),
        ),
        literal("later"),
    ),
    else_=type_coerce(BatchItem.state, String),
)
"""Needs the item joined with ITS_DOWNLOAD, if there is one."""
