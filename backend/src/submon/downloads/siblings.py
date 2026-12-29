"""What one episode says about the timing of another.

A release of a season is cut and timed in one go. So when a correction is only likely for one episode, and the
same one is confirmed for another of the same release, it is right for both.
"""

import re
from pathlib import PurePath

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from submon.db.models import Download, DownloadState, Episode, MediaFile, MediaFileTitle
from submon.extensions import SUBTITLES, VIDEOS
from submon.names.fold import fold

_PICTURE = re.compile(r"(?<![0-9a-z])[0-9]{3,4}[pi](?![0-9a-z])", re.IGNORECASE)
_FEWEST_WORDS = 4
"""Names that a program gave often say no more than "1080p", which is so of many releases."""
_SAME = 0.3
"""Seconds. Moving by less makes no subtitle better."""
_KEPT = (DownloadState.CHECKING, DownloadState.ASKING, DownloadState.SAVING, DownloadState.SAVED)


def confirmed_by_another(db: Session, row: Download) -> bool:
    """Whether another episode confirms the correction that is suggested for this one."""
    return any(_agree(row.sync, other.sync) for other in _of_the_same_release(db, row))


def confirmed_by_this(db: Session, row: Download) -> list[Download]:
    """Those that ask the owner about the correction that is confirmed for this one."""
    return [
        other
        for other in _of_the_same_release(db, row)
        if other.state is DownloadState.ASKING
        and other.question == "timing_unconfirmed"
        and _agree(other.sync, row.sync)
    ]


def _agree(likely: dict[str, object] | None, confirmed: dict[str, object] | None) -> bool:
    suggestion = (likely or {}).get("suggestion")
    if not isinstance(suggestion, dict) or not confirmed or confirmed.get("verdict") != "corrected":
        return False
    if confirmed.get("moved"):
        # The owner found that the correction does not fit.
        return False
    offset = confirmed.get("offset")
    return (
        isinstance(offset, float)
        and suggestion["scale"] == confirmed.get("scale")
        and abs(suggestion["offset"] - offset) <= _SAME
    )


def _of_the_same_release(db: Session, row: Download) -> list[Download]:
    """Those for other episodes of the season, where both video and subtitle are of the same release."""
    file = db.get_one(MediaFile, row.media_file_id)
    if file.missing_since is not None or file.version != row.file_version:
        return []
    its, others = aliased(Episode), aliased(Episode)
    link, same = aliased(MediaFileTitle), aliased(MediaFileTitle)
    of_its_episodes = (
        select(same.media_file_id)
        .join(link, link.episode_id == same.episode_id)
        .where(link.media_file_id == row.media_file_id)
    )
    found = db.execute(
        select(Download, MediaFile.path)
        .join(MediaFile, MediaFile.id == Download.media_file_id)
        .join(MediaFileTitle, MediaFileTitle.media_file_id == MediaFile.id)
        .join(others, others.id == MediaFileTitle.episode_id)
        .join(its, (its.title_id == others.title_id) & (its.season == others.season))
        .join(link, link.episode_id == its.id)
        .where(
            link.media_file_id == row.media_file_id,
            Download.media_file_id.not_in(of_its_episodes),
            *(Download.file_version == MediaFile.version, MediaFile.missing_since.is_(None)),
            Download.state.in_(_KEPT),
        )
        .distinct()
    ).all()
    video = _release(file.path)
    subtitle = _release(row.candidate["release"])
    if video is None or subtitle is None:
        return []
    return [
        other
        for other, path in found
        if _release(path) == video and _release(other.candidate["release"]) == subtitle
    ]


def _release(name: str | None) -> str | None:
    """What stands behind the name of the episode, such as "1080p AMZN WEB-DL H 264-FLUX"."""
    file = PurePath(name or "")
    is_ending = file.suffix.lower().removeprefix(".") in VIDEOS | SUBTITLES
    plain = file.stem if is_ending else file.name
    if not (picture := _PICTURE.search(plain)):
        return None
    said = plain[picture.start() :]
    return fold(said) if len(re.findall(r"[^\W_]+", said)) >= _FEWEST_WORDS else None
