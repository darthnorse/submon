"""Which folders have something new, going by what the media server added last."""

import os
from collections import defaultdict
from collections.abc import Iterable
from pathlib import PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session

from submon.db.models import MediaFile, Root
from submon.library.catalog import form_of_path, is_looked_for
from submon.library.folders import to_relative
from submon.library.walk import Rules
from submon.servers.base import Newest


def folders_to_scan(db: Session, root: Root, listed: Iterable[Newest]) -> dict[str, tuple[Newest, ...]]:
    """By their folder below the root, the videos that SubMon does not know as the server has them."""
    rules = Rules(root.exclusions)
    looked_for: dict[bytes, tuple[PurePosixPath, Newest]] = {}
    for each in listed:
        path = to_relative(root.server_folder, each.file)
        if path and is_looked_for(raw_path := os.fsencode(path), rules):
            looked_for[raw_path] = path, each
    present = select(MediaFile.raw_path, MediaFile.size).where(
        MediaFile.root_id == root.id, MediaFile.missing_since.is_(None)
    )
    known = dict(db.execute(present.where(MediaFile.raw_path.in_(looked_for))).all())
    if known.keys() != looked_for.keys():
        # The server can write the same name in another Unicode form.
        by_form = {form_of_path(raw_path): size for raw_path, size in db.execute(present)}
        known |= {
            raw: by_form[form_of_path(raw)]
            for raw in looked_for.keys() - known
            if form_of_path(raw) in by_form
        }
    found: defaultdict[str, list[Newest]] = defaultdict(list)
    for raw_path, (path, each) in looked_for.items():
        if raw_path not in known or each.size not in (None, known[raw_path]):
            found[str(path.parent)].append(each)
    return {folder: tuple(videos) for folder, videos in found.items()}
