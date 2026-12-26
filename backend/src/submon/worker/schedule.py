from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from submon.db.engine import lock_writes
from submon.db.models import Actor, Root, Scan, ScanState, Setting

SCHEDULES = ("nightly", "six_hours", "manual")
MOST_PROBE_WORKERS = 16
MOST_LANGUAGE_WORKERS = 8
_NIGHTLY = time(4)
_SIX_HOURS = timedelta(hours=6)
_ACTIVE = (ScanState.QUEUED, ScanState.RUNNING)


@dataclass(frozen=True)
class Settings:
    probe_workers: int = 4
    language_workers: int = 4
    schedule: str = "nightly"
    paused: bool = False


def read_settings(db: Session) -> Settings:
    """A value that makes no sense falls back to its default."""
    stored: dict[str, Any] = dict(db.execute(select(Setting.name, Setting.value)).all())
    default = Settings()

    def workers(name: str, most: int) -> int:
        value = stored.get(name)
        fits = isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= most
        return value if fits else getattr(default, name)  # type: ignore[return-value]

    schedule, paused = stored.get("schedule"), stored.get("paused")
    return Settings(
        probe_workers=workers("probe_workers", MOST_PROBE_WORKERS),
        language_workers=workers("language_workers", MOST_LANGUAGE_WORKERS),
        schedule=schedule if schedule in SCHEDULES else default.schedule,
        paused=paused if isinstance(paused, bool) else default.paused,
    )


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
    recent = select(Scan.id).where(Scan.root_id == Root.id, or_(Scan.state.in_(_ACTIVE), since))
    for root_id in db.scalars(select(Root.id).where(~recent.exists())).all():
        request_scan(db, root_id, Actor.SCHEDULE)


def request_scan(db: Session, root_id: int, actor: Actor, *, accept_changes: bool = False) -> Scan:
    """Queues a scan, or gives the one that is already queued or running.

    `accept_changes` is the owner's answer to a scan that ended `needs_confirmation`, or `failed` because the
    folder was not recognized. A scan that is running then finishes first.
    """
    # Before the look, or the worker could start a queued scan in between, without the owner's answer.
    lock_writes(db)
    scans = select(Scan).where(Scan.root_id == root_id, Scan.state.in_(_ACTIVE)).order_by(Scan.id)
    active = db.scalars(scans, execution_options={"populate_existing": True}).all()
    if actor is Actor.OWNER:
        for scan in active:
            # Pausing holds back only what the schedule started.
            scan.started_by = actor
    for scan in active:
        if scan.state is ScanState.QUEUED or not accept_changes:
            scan.accept_changes = scan.accept_changes or accept_changes
            return scan
    scan = Scan(root_id=root_id, started_by=actor, accept_changes=accept_changes)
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
        .where(Scan.id == scan_id, Scan.state.in_(_ACTIVE))
        # Without a start, the schedule would take it for a scan that never was.
        .values(state=state, error=problem, finished=now, started=func.coalesce(Scan.started, now))
    )


def next_scan(db: Session, *, paused: bool) -> Scan | None:
    """The one that was running goes first, as after a crash, then what the owner asked for."""
    waiting = select(Scan).where(Scan.state.in_(_ACTIVE))
    if paused:
        waiting = waiting.where(Scan.started_by == Actor.OWNER)
    first = (Scan.state != ScanState.RUNNING, Scan.started_by != Actor.OWNER, Scan.id)
    return db.scalars(waiting.order_by(*first).limit(1)).first()
