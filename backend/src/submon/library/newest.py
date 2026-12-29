"""Which folders have something new, going by what the media server added last."""

import os
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from pathlib import PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session

from submon.db.models import MediaFile, Root
from submon.extensions import VIDEOS
from submon.library.folders import to_relative
from submon.library.walk import Rules, position_of
from submon.servers.base import Newest


def folders_to_scan(db: Session, root: Root, listed: Iterable[Newest]) -> dict[str, tuple[Newest, ...]]:
    """By their folder below the root, the videos that SubMon does not know as the server has them."""
    rules = Rules(root.exclusions)
    looked_for: dict[bytes, tuple[PurePosixPath, Newest]] = {}
    for each in listed:
        path = to_relative(root.server_folder, each.file)
        if path and path.suffix[1:].lower() in VIDEOS and not rules.skip_file(position_of(path)):
            looked_for[os.fsencode(path)] = path, each
    present = select(MediaFile.raw_path, MediaFile.size).where(
        MediaFile.root_id == root.id, MediaFile.missing_since.is_(None)
    )
    known = dict(db.execute(present.where(MediaFile.raw_path.in_(looked_for))).all())
    if known.keys() != looked_for.keys():
        # The server can write the same name in another Unicode form.
        by_form = {_form(raw_path): size for raw_path, size in db.execute(present)}
        known |= {raw: by_form[_form(raw)] for raw in looked_for.keys() - known if _form(raw) in by_form}
    found: defaultdict[str, list[Newest]] = defaultdict(list)
    for raw_path, (path, each) in looked_for.items():
        if raw_path not in known or each.size not in (None, known[raw_path]):
            found[str(path.parent)].append(each)
    return {folder: tuple(videos) for folder, videos in found.items()}


def _form(raw_path: bytes) -> str:
    return unicodedata.normalize("NFC", os.fsdecode(raw_path))
