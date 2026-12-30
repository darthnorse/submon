"""The connection to one subtitle site."""

import hashlib
import logging
import math
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Literal

from sqlalchemy import Delete, Update, delete, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from submon.db.engine import lock_writes
from submon.db.models import Provider
from submon.providers.base import (
    Candidate,
    FailureKind,
    ProviderAdapter,
    ProviderFailure,
    Quota,
    VideoQuery,
    base_language,
)
from submon.providers.sites import Credentials, Site

_log = logging.getLogger(__name__)

SIGN_IN_LIMIT = 20.0
SEARCH_LIMIT = 30.0
_QUOTA_LIMIT = 5.0
_ALLOWANCE_LIMIT = 10.0
_USUAL_WAIT = 60.0
"""Seconds, when the provider says that it has a limit but not for how long."""
_ASK_WHAT_IS_LEFT_EVERY = 600.0
_LOOK_AT_RESERVE_EVERY = 3600.0
"""Seconds, as the owner can change the reserve at any time."""
_LONGEST_WAIT = 48 * 3600.0
_NO_ANSWER = timedelta(minutes=1)
_LONGEST_NO_ANSWER = timedelta(hours=1)

type _Asked = Literal["search", "download", "quota"]
type Asker = Literal["owner", "batch", "automation"]
"""Who asks: the owner by hand, a batch of theirs, or SubMon by itself."""
type AccountProblem = Literal["auth", "password_lost"]
type RefusalCode = Literal[
    "no_app_key", "no_account", "auth", "password_lost", "language_not_offered", "unknown_file",
    "not_identified", "search_again",
]  # fmt: skip


@dataclass(frozen=True)
class Mark:
    """How many downloads of a site's day are left alone, but at most one part in `share` of them."""

    downloads: int
    share: int


class Refused(Exception):
    """Without asking the provider. The message can be shown to the owner."""

    def __init__(self, code: RefusalCode, message: str) -> None:
        super().__init__(message)
        self.code = code


class Account:
    """What is stored for a site, and the connection made of it, which keeps its token in memory.

    One thing at a time is asked of the site, so there is never more than one sign-in."""

    def __init__(self, site: Site, sessions: sessionmaker[Session], app_key: str | None = None) -> None:
        self.site = site
        self._sessions = sessions
        self._app_key = app_key
        self._asking = threading.Lock()
        self._open: tuple[Credentials, ProviderAdapter] | None = None
        self._changing = threading.Lock()
        """For `_open` and `_ends`, and never held for long."""
        self._ends = 0
        """How often it was switched off or removed."""
        self._user: str | None = None
        """Who the pauses are for, as a digest."""
        self._pauses: dict[_Asked, float] = {}
        """Until when the site itself wants to be left alone."""
        self._rests: dict[tuple[_Asked, bool], tuple[int, float]] = {}
        """After no answer: how often in a row and until when, apart for what SubMon asked by itself."""
        self._left: tuple[float, Quota | None] | None = None
        """What was left of the downloads when the provider was last asked, and when."""
        self._last_quota: Quota | None = None

    @property
    def lacks_app_key(self) -> bool:
        return self.site.needs_app_key and self._app_key is None

    def store(self, credentials: Credentials) -> None:
        """Switches the site on if it accepts these, and it was not switched off meanwhile."""
        self._require_app_key()
        ends = self._ends
        with self._turn(SIGN_IN_LIMIT) as left:
            adapter = self.site.connect(credentials, self._app_key)
            adapter.prove(timeout=left())
            with self._sessions.begin() as db:
                lock_writes(db)
                if self._ends != ends:
                    raise Refused("no_account", f"{self.site.name} was switched off during the sign-in.")
                row = stored(db, self.site) or Provider(site=self.site.id)
                row.user_name, row.secret = credentials.user_name, credentials.secret
                row.options, row.problem_code = dict(credentials.options), None
                row.is_on = True
                db.add(row)
                self._keep((credentials, adapter), ends)
            self._note_user(credentials)

    def switch_on(self) -> None:
        """With what is stored. Raises Refused when that is nothing."""
        self._require_app_key()
        with self._sessions.begin() as db:
            lock_writes(db)
            row = stored(db, self.site)
            if row is None:
                raise Refused("no_account", f"Nothing is stored for {self.site.name}.")
            row.is_on = True

    def switch_off(self) -> None:
        """Keeps what is stored."""
        self._end(update(Provider).values(is_on=False))

    def remove(self) -> None:
        self._end(delete(Provider))

    def _end(self, change: Update | Delete) -> None:
        """Does not wait for a request that is being made. What that one learns is not kept."""
        with self._sessions.begin() as db:
            lock_writes(db)
            with self._changing:
                self._ends += 1
                self._open = None
            db.execute(change.where(Provider.site == self.site.id))

    def search(
        self, video: VideoQuery, languages: frozenset[str], *, asker: Asker = "owner"
    ) -> tuple[list[Candidate], Quota | None] | None:
        """What was found, and for the owner what is left of the allowance if that can be learned, which can
        take a request of its own. None when the site cannot look for that."""

        def ask(adapter: ProviderAdapter, within: float) -> tuple[list[Candidate], Quota | None] | None:
            offered = {base_language(tag) for tag in adapter.capabilities.languages}
            if offered.isdisjoint(base_language(tag) for tag in languages):
                return None
            if adapter.capabilities.needs_id and not (video.imdb_id or video.tmdb_id):
                return None
            end = monotonic() + within
            found = self._heeding("search", asker, lambda: adapter.search(video, languages, timeout=within))
            if asker != "owner":
                return found, None
            quota = self._quota(adapter, end - monotonic())
            self._last_quota = quota or self._last_quota
            return found, quota

        return self.use(ask, within=SEARCH_LIMIT)

    def fetch(self, candidate: Candidate, *, within: float, asker: Asker = "owner") -> bytes:
        self._left = None

        def ask(adapter: ProviderAdapter, within: float) -> bytes:
            return self._heeding("download", asker, lambda: adapter.fetch(candidate, timeout=within))

        return self.use(ask, within=within)

    def allowance(self, *, asker: Asker = "owner") -> Quota | None:
        """What is left of the downloads. Raises Refused or ProviderFailure."""

        def ask(adapter: ProviderAdapter, within: float) -> Quota | None:
            return self._heeding("quota", asker, lambda: adapter.quota(timeout=within))

        quota = self.use(ask, within=_ALLOWANCE_LIMIT)
        self._last_quota = quota
        return quota

    def wait_for_download(self) -> float:
        """Seconds that the provider still wants no download."""
        return self._wait("download")

    def wait_for_batch(self, asker: Asker) -> tuple[float, FailureKind]:
        """Seconds until a batch may use the site, and why it has to wait. Not for the site to say what is
        left, which only the reserve needs."""
        limited = max(self._wait("download"), self._wait("search"))
        rests = [
            until
            for (what, by_itself), (_, until) in list(self._rests.items())
            if what != "quota" and (asker == "automation" or not by_itself)
        ]
        rested = max(rests, default=0.0) - monotonic()
        if limited >= rested:
            return limited, FailureKind.RATE_LIMIT
        return rested, FailureKind.TRANSIENT

    def wait_for_reserve(self, mark: Mark) -> float:
        """Seconds until more downloads than that may be left again. The provider is asked now and then.
        Raises Refused or ProviderFailure."""
        if not mark.downloads:
            return 0.0
        if self._left is None or monotonic() - self._left[0] > _ASK_WHAT_IS_LEFT_EVERY:
            rested = self._rests.get(("quota", True), (0, 0.0))[1] - monotonic()
            if rested > 0:
                message = "did not say what is left a moment ago"
                raise ProviderFailure(FailureKind.TRANSIENT, message, retry_after=rested)
            self._left = monotonic(), self.allowance(asker="automation")
        quota = self._left[1]
        if quota is None or quota.remaining is None:
            return 0.0
        if quota.remaining > (
            mark.downloads if quota.limit is None else min(mark.downloads, quota.limit // mark.share)
        ):
            return 0.0
        until = (quota.resets_at - datetime.now(UTC)).total_seconds() if quota.resets_at else math.inf
        return min(max(until, _USUAL_WAIT), _LOOK_AT_RESERVE_EVERY)

    def room(self) -> float:
        """How freely it can be used: more than 1 without a limit, else the share that was last known to be
        left, and nothing when that is not known."""
        if self.site.limit == "none":
            return 2.0
        quota = self._last_quota
        if quota is None or quota.remaining is None or not quota.limit:
            return 0.0
        return min(1.0, quota.remaining / quota.limit)

    def _wait(self, what: _Asked) -> float:
        return max(0.0, self._pauses.get(what, 0.0) - monotonic())

    def _heeding[Answer](self, what: _Asked, asker: Asker, ask: Callable[[], Answer]) -> Answer:
        """Asks unless the site wants to be left alone, and notes what comes of it."""
        if wait := self._wait(what):
            raise ProviderFailure(FailureKind.RATE_LIMIT, "asked to wait", retry_after=wait)
        rest = what, asker == "automation"
        try:
            answer = ask()
        except ProviderFailure as failure:
            if failure.kind is FailureKind.RATE_LIMIT:
                self._pauses[what] = monotonic() + wait_after(failure)
            elif failure.kind is FailureKind.TRANSIENT and asker != "owner":
                before = self._rests.get(rest, (0, 0.0))[0]
                grown = growing_pause(before, _NO_ANSWER, _LONGEST_NO_ANSWER).total_seconds()
                pause = max(grown, wait_after(failure) if failure.retry_after else 0.0)
                self._rests[rest] = before + 1, monotonic() + pause
                failure.retry_after = pause
            raise
        for by_itself in (True, False):
            self._rests.pop((what, by_itself), None)
        return answer

    def use[Answer](self, ask: Callable[[ProviderAdapter, float], Answer], *, within: float) -> Answer:
        """Calls `ask` with the connection and the seconds it may take. Raises Refused or ProviderFailure."""
        with self._turn(within) as left:
            credentials, adapter = self._connection()
            try:
                return ask(adapter, left())
            except ProviderFailure as failure:
                _log.warning("%s: %s (%s)", self.site.name, failure, failure.kind)
                if failure.kind is FailureKind.AUTH:
                    self._mark_refused(credentials)
                raise

    @contextmanager
    def _turn(self, within: float) -> Iterator[Callable[[], float]]:
        """Gives what is left of these seconds."""
        end = monotonic() + within
        try:
            if not self._asking.acquire(timeout=within):
                raise ProviderFailure(FailureKind.TRANSIENT, "is still busy with another request")
            try:
                yield lambda: max(0.1, end - monotonic())
            finally:
                self._asking.release()
        except ProviderFailure as failure:
            failure.site = self.site.name
            raise

    def _connection(self) -> tuple[Credentials, ProviderAdapter]:
        self._require_app_key()
        name, ends = self.site.name, self._ends
        with self._sessions() as db:
            row = stored(db, self.site)
        if row is None or not row.is_on:
            raise Refused("no_account", f"Turn {name} on in the settings first.")
        problem = problem_of(row, self.site)
        if problem == "password_lost":
            message = f"SubMon can no longer read what it stored for {name}. Enter it again."
            raise Refused("password_lost", message)
        # The provider wants no more requests with credentials it has refused.
        if problem == "auth":
            raise Refused(
                "auth", f"{name} refused what SubMon signed in with. Enter it again in the settings."
            )
        credentials = credentials_of(row)
        self._note_user(credentials)
        opened = self._open
        if opened is None or opened[0] != credentials:
            opened = credentials, self.site.connect(credentials, self._app_key)
            self._keep(opened, ends)
        return opened

    def _keep(self, opened: tuple[Credentials, ProviderAdapter], ends: int) -> None:
        with self._changing:
            if self._ends == ends:
                self._open = opened

    def _note_user(self, credentials: Credentials) -> None:
        # Without a name, only the key tells one user from another.
        who = credentials.secret if credentials.user_name is None else credentials.user_name
        told = repr((credentials.user_name is None, who, sorted(credentials.options.items())))
        user = hashlib.sha256(told.encode()).hexdigest()
        if user != self._user:
            self._user = user
            self._left = self._last_quota = None
            self._pauses.clear()
            self._rests.clear()

    def _require_app_key(self) -> None:
        if self.lacks_app_key:
            name = self.site.name
            raise Refused("no_app_key", f"This SubMon has no key for {name}, so it cannot use it.")

    def _mark_refused(self, credentials: Credentials) -> None:
        self._open = None
        try:
            with self._sessions.begin() as db:
                lock_writes(db)
                row = stored(db, self.site)
                if row and credentials_of(row) == credentials:
                    row.problem_code = "auth"
        except SQLAlchemyError as error:
            # The caller must learn what the provider said, and the next request notes it.
            _log.warning("A refused account could not be noted: %s", type(error).__name__)

    def _quota(self, adapter: ProviderAdapter, left: float) -> Quota | None:
        """Worth neither a failed search nor a long wait."""
        try:
            within = max(0.1, min(left, _QUOTA_LIMIT))
            return self._heeding("quota", "owner", lambda: adapter.quota(timeout=within))
        except ProviderFailure as failure:
            _log.info("%s did not say what is left: %s", self.site.name, failure)
            return None


def stored(db: Session, site: Site) -> Provider | None:
    return db.scalars(select(Provider).where(Provider.site == site.id)).one_or_none()


def credentials_of(row: Provider) -> Credentials:
    return Credentials(row.user_name, row.secret, row.options)


def problem_of(row: Provider, site: Site) -> AccountProblem | None:
    if site.needs != "nothing" and row.secret is None:
        return "password_lost"
    return "auth" if row.problem_code == "auth" else None


def wait_after(failure: ProviderFailure) -> float:
    """Seconds until the next try."""
    return min(failure.retry_after or _USUAL_WAIT, _LONGEST_WAIT)


def growing_pause(before: int, first: timedelta, longest: timedelta) -> timedelta:
    return min(first * 2 ** min(before, 10), longest)
