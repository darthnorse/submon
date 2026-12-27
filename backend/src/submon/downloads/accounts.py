import logging
import threading
from collections.abc import Callable
from time import monotonic
from typing import Literal, Protocol

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from submon.db.engine import lock_writes
from submon.db.models import ProviderAccount
from submon.providers.base import (
    Candidate,
    FailureKind,
    ProviderAdapter,
    ProviderFailure,
    Quota,
    VideoQuery,
    base_language,
)

_log = logging.getLogger(__name__)

PROVIDER = "opensubtitlescom"
SIGN_IN_LIMIT = 20.0
SEARCH_LIMIT = 30.0
_QUOTA_LIMIT = 5.0
_USUAL_WAIT = 60.0
"""Seconds, when the provider says that it has a limit but not for how long."""
_LONGEST_WAIT = 48 * 3600.0

type _Account = tuple[str, str, bool]
"""User name, password and whether it is a VIP account."""
type AccountProblem = Literal["auth", "password_lost"]
type RefusalCode = Literal[
    "no_app_key", "no_account", "auth", "password_lost", "language_not_offered", "unknown_file",
    "not_identified", "search_again",
]  # fmt: skip


class Refused(Exception):
    """Without asking the provider. The message can be shown to the owner."""

    def __init__(self, code: RefusalCode, message: str) -> None:
        super().__init__(message)
        self.code = code


class Connect(Protocol):
    def __call__(self, *, api_key: str, username: str, password: str, vip: bool) -> ProviderAdapter: ...


def _opensubtitles(*, api_key: str, username: str, password: str, vip: bool) -> ProviderAdapter:
    # Loading Subliminal takes about as long as all the rest of SubMon.
    from submon.providers.subliminal_adapter import opensubtitles_com

    return opensubtitles_com(api_key=api_key, username=username, password=password, vip=vip)


class Accounts:
    """The stored account, and the connection made of it, which keeps its token in memory.

    One thing at a time is asked of the provider, so there is never more than one sign-in."""

    def __init__(
        self, sessions: sessionmaker[Session], app_key: str | None, connect: Connect | None = None
    ) -> None:
        self._sessions = sessions
        self._app_key = app_key
        self._connect = connect or _opensubtitles
        self._asking = threading.Lock()
        self._open: tuple[_Account, ProviderAdapter] | None = None
        self._search_from = 0.0

    @property
    def has_app_key(self) -> bool:
        return self._app_key is not None

    def sign_in(self, user_name: str, password: str, *, vip: bool) -> None:
        """Stores the account if the provider accepts it."""
        key = self._key()
        end = monotonic() + SIGN_IN_LIMIT
        self._wait_for_turn(SIGN_IN_LIMIT)
        try:
            adapter = self._connect(api_key=key, username=user_name, password=password, vip=vip)
            # It signs in for that, which proves the account.
            adapter.quota(timeout=max(0.1, end - monotonic()))
            with self._sessions.begin() as db:
                lock_writes(db)
                account = stored_account(db) or ProviderAccount(provider=PROVIDER)
                account.user_name, account.password, account.vip = user_name, password, vip
                account.problem_code = None
                db.add(account)
            self._open = (user_name, password, vip), adapter
        finally:
            self._asking.release()

    def remove(self) -> None:
        with self._sessions.begin() as db:
            db.execute(delete(ProviderAccount).where(ProviderAccount.provider == PROVIDER))
        self._open = None

    def search(self, video: VideoQuery, languages: frozenset[str]) -> tuple[list[Candidate], Quota | None]:
        """What was found, and what is left of the allowance if that can be learned."""

        def ask(adapter: ProviderAdapter, within: float) -> tuple[list[Candidate], Quota | None]:
            offered = {base_language(tag) for tag in adapter.capabilities.languages}
            if offered.isdisjoint(base_language(tag) for tag in languages):
                raise Refused("language_not_offered", "OpenSubtitles.com does not have this language.")
            if (wait := self._search_from - monotonic()) > 0:
                raise ProviderFailure(FailureKind.RATE_LIMIT, "asked to wait", retry_after=wait)
            end = monotonic() + within
            try:
                found = adapter.search(video, languages, timeout=within)
            except ProviderFailure as failure:
                if failure.kind is FailureKind.RATE_LIMIT:
                    self._search_from = monotonic() + wait_after(failure)
                raise
            return found, _quota(adapter, end - monotonic())

        return self.use(ask, within=SEARCH_LIMIT)

    def use[Answer](self, ask: Callable[[ProviderAdapter, float], Answer], *, within: float) -> Answer:
        """Calls `ask` with the connection and the seconds it may take. Raises Refused or ProviderFailure."""
        end = monotonic() + within
        self._wait_for_turn(within)
        try:
            account, adapter = self._connection()
            try:
                return ask(adapter, max(0.1, end - monotonic()))
            except ProviderFailure as failure:
                _log.warning("OpenSubtitles.com: %s (%s)", failure, failure.kind)
                if failure.kind is FailureKind.AUTH:
                    self._mark_refused(account)
                raise
        finally:
            self._asking.release()

    def _wait_for_turn(self, within: float) -> None:
        if not self._asking.acquire(timeout=within):
            raise ProviderFailure(FailureKind.TRANSIENT, "is still busy with another request")

    def _connection(self) -> tuple[_Account, ProviderAdapter]:
        key = self._key()
        with self._sessions() as db:
            row = stored_account(db)
        if row is None:
            raise Refused("no_account", "Enter your account at OpenSubtitles.com in the settings first.")
        if row.password is None:
            message = "SubMon can no longer read the stored password for OpenSubtitles.com. Enter it again."
            raise Refused("password_lost", message)
        # The provider wants no more requests with credentials it has refused.
        if row.problem_code == "auth":
            raise Refused("auth", "OpenSubtitles.com refused this account. Enter it again in the settings.")
        account = row.user_name, row.password, row.vip
        opened = self._open
        if opened is None or opened[0] != account:
            adapter = self._connect(api_key=key, username=row.user_name, password=row.password, vip=row.vip)
            opened = account, adapter
            self._open = opened
        return opened

    def _key(self) -> str:
        if self._app_key is None:
            raise Refused("no_app_key", "This SubMon has no key for OpenSubtitles.com, so it cannot use it.")
        return self._app_key

    def _mark_refused(self, account: _Account) -> None:
        self._open = None
        with self._sessions.begin() as db:
            lock_writes(db)
            row = stored_account(db)
            if row and (row.user_name, row.password, row.vip) == account:
                row.problem_code = "auth"


def stored_account(db: Session) -> ProviderAccount | None:
    return db.scalars(select(ProviderAccount).where(ProviderAccount.provider == PROVIDER)).one_or_none()


def problem_of(account: ProviderAccount) -> AccountProblem | None:
    if account.password is None:
        return "password_lost"
    return "auth" if account.problem_code == "auth" else None


def wait_after(failure: ProviderFailure) -> float:
    """Seconds until the next try."""
    return min(failure.retry_after or _USUAL_WAIT, _LONGEST_WAIT)


def _quota(adapter: ProviderAdapter, left: float) -> Quota | None:
    """Worth neither a failed search nor a long wait."""
    try:
        return adapter.quota(timeout=max(0.1, min(left, _QUOTA_LIMIT)))
    except ProviderFailure as failure:
        _log.info("OpenSubtitles.com did not say what is left: %s", failure)
        return None
