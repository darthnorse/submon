from collections.abc import Callable, Collection, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, Literal, get_args

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from submon.db.engine import lock_writes
from submon.db.models import ACTIVE_SCANS, Actor, Event, EventKind, Root, Scan, ScanState, Setting

type Schedule = Literal["nightly", "six_hours", "manual"]
type TimingCheck = Literal["always", "unless_exact_file", "never"]
"""When the timing of a download is checked, which reads the whole video. `unless_exact_file`: not when the
provider knows the subtitle for a file with the same fingerprint."""
SCHEDULES: tuple[str, ...] = get_args(Schedule.__value__)
_TIMING_CHECKS: tuple[str, ...] = get_args(TimingCheck.__value__)
MOST_PROBE_WORKERS = 16
MOST_LANGUAGE_WORKERS = 8
MOST_RESERVED = 1000
_NIGHTLY = time(4)
_SIX_HOURS = timedelta(hours=6)


@dataclass(frozen=True)
class Settings:
    probe_workers: int = 4
    language_workers: int = 4
    schedule: Schedule = "nightly"
    paused: bool = False
    timing_check: TimingCheck = "always"
    reserve: int = 20
    """Downloads of each day that SubMon leaves for the owner when it gets subtitles by itself."""


def _count(most: int, *, least: int = 1) -> Callable[[object], bool]:
    return lambda value: isinstance(value, int) and not isinstance(value, bool) and least <= value <= most


_FITS: dict[str, Callable[[object], bool]] = {
    "probe_workers": _count(MOST_PROBE_WORKERS),
    "language_workers": _count(MOST_LANGUAGE_WORKERS),
    "schedule": lambda value: value in SCHEDULES,
    "paused": lambda value: isinstance(value, bool),
    "timing_check": lambda value: value in _TIMING_CHECKS,
    "reserve": _count(MOST_RESERVED, least=0),
}


def read_settings(db: Session) -> Settings:
    """A value that makes no sense falls back to its default."""
    stored: dict[str, Any] = dict(db.execute(select(Setting.name, Setting.value)).all())
    return Settings(
        **{name: stored[name] for name, fits in _FITS.items() if name in stored and fits(stored[name])}
    )


def change_settings(db: Session, changes: Mapping[str, object]) -> None:
    """Raises ValueError with the names of those that `read_settings` would not accept."""
    if wrong := [name for name, value in changes.items() if name not in _FITS or not _FITS[name](value)]:
        raise ValueError(*wrong)
    lock_writes(db)
    before = asdict(read_settings(db))
    if changed := {name: value for name, value in changes.items() if value != before[name]}:
        detail = {"type": "settings", "from": {name: before[name] for name in changed}, "to": changed}
        db.add(Event(at=datetime.now(UTC), kind=EventKind.SETTINGS_CHANGED, actor=Actor.OWNER, detail=detail))
    stored = {row.name: row for row in db.scalars(select(Setting).where(Setting.name.in_(changes)))}
    for name, value in changes.items():
        if name in stored:
            stored[name].value = value
        else:
            db.add(Setting(name=name, value=value))


def last_due(schedule: str, now: datetime) -> datetime | None:
    """When a scan should last have started. The night begins at 04:00 in the zone of this machine (`TZ`)."""
    if schedule == "manual":
        return None
    if schedule == "six_hours":
        return now - _SIX_HOURS
    today = now.astimezone().date()
    # A time without a zone is read as local. One that exists twice is the first, and one that is skipped
    # when the clocks change is the moment they do.
    due = datetime.combine(today, _NIGHTLY).astimezone(UTC)
    return due if due <= now else datetime.combine(today - timedelta(days=1), _NIGHTLY).astimezone(UTC)


def queue_due(db: Session, settings: Settings, now: datetime) -> None:
    due = None if settings.paused else last_due(settings.schedule, now)
    if due is None:
        return
    # One in the future, from before a clock was put right, says nothing.
    since = and_(Scan.started >= due, Scan.started <= now)
    whole = Scan.root_id == Root.id, Scan.folders.is_(None)
    recent = select(Scan.id).where(*whole, or_(Scan.state.in_(ACTIVE_SCANS), since))
    for root_id in db.scalars(select(Root.id).where(~recent.exists())).all():
        request_scan(db, root_id, Actor.SCHEDULE)


def request_scan(
    db: Session,
    root_id: int,
    actor: Actor,
    *,
    accept_changes: bool = False,
    folders: Collection[str] | None = None,
) -> Scan:
    """Queues a scan, or gives the one that is already queued or running.

    `accept_changes` is the owner's answer to a scan that ended `needs_confirmation`, or `failed` because the
    folder was not recognized. A scan that is running then finishes first.

    With `folders` only these are looked at. A scan that is running may be past them already, so it finishes
    first too.
    """
    # Before the look, or the worker could start a queued scan in between, without the owner's answer.
    lock_writes(db)
    scans = select(Scan).where(Scan.root_id == root_id, Scan.state.in_(ACTIVE_SCANS)).order_by(Scan.id)
    active = db.scalars(scans, execution_options={"populate_existing": True}).all()
    if folders is not None:
        for scan in active:
            if scan.state is ScanState.QUEUED:
                if actor is Actor.OWNER:
                    scan.started_by = actor
                if scan.folders is not None:
                    scan.folders = sorted({*scan.folders, *folders})
                return scan
        return _queue(db, Scan(root_id=root_id, started_by=actor, folders=sorted(folders)))
    if actor is Actor.OWNER:
        for scan in active:
            # Pausing holds back only what the schedule started.
            scan.started_by = actor
    for scan in active:
        if scan.state is ScanState.QUEUED or (scan.folders is None and not accept_changes):
            scan.folders = None
            scan.accept_changes = scan.accept_changes or accept_changes
            return scan
    return _queue(db, Scan(root_id=root_id, started_by=actor, accept_changes=accept_changes))


def _queue(db: Session, scan: Scan) -> Scan:
    db.add(scan)
    db.flush()
    return scan


def stop_scan(db: Session, scan_id: int) -> None:
    """A running scan notices before it writes again. What it found until then stays."""
    end_scan(db, scan_id, ScanState.STOPPED)


def end_scan(db: Session, scan_id: int, state: ScanState, problem: str | None = None) -> None:
    now = datetime.now(UTC)
    db.execute(
        update(Scan)
        .where(Scan.id == scan_id, Scan.state.in_(ACTIVE_SCANS))
        # Without a start, the schedule would take it for a scan that never was.
        .values(state=state, error=problem, finished=now, started=func.coalesce(Scan.started, now))
    )


def next_scan(db: Session, *, paused: bool) -> Scan | None:
    """The one that was running goes first, as after a crash, then what the owner asked for."""
    waiting = select(Scan).where(Scan.state.in_(ACTIVE_SCANS))
    if paused:
        waiting = waiting.where(Scan.started_by == Actor.OWNER)
    first = (Scan.state != ScanState.RUNNING, Scan.started_by != Actor.OWNER, Scan.id)
    return db.scalars(waiting.order_by(*first).limit(1)).first()
