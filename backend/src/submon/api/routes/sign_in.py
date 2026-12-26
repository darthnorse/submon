import secrets
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from submon.api.auth import COOKIE, is_signed_in, session_key, signed_out
from submon.api.errors import ApiError
from submon.api.routes.servers import (
    ASK_LIMIT,
    Found,
    FreeSessions,
    Sessions,
    asking,
    cannot_ask,
    changed_meanwhile,
    first_answer,
    is_server,
    meant_addresses,
    replaced_server,
    store_server,
)
from submon.api.schemas import (
    PlexChoose,
    PlexServer,
    PlexSignIn,
    PlexSignInBody,
    PlexSignInState,
    ServerItem,
    UserSignIn,
)
from submon.api.service import Background
from submon.db.engine import lock_writes
from submon.db.models import MediaServer, Setting
from submon.kinds import ServerKind
from submon.servers.base import ServerError, another_server, connect, identify
from submon.servers.plex_account import PlexAccount, PlexChoice, PlexHosts, SignIn, SignInExpired, reach
from submon.servers.user_sign_in import sign_in

ASK_EVERY = 2.0
CHOOSE_WITHIN = 900.0
"""Seconds that the servers of an account are kept for the owner to choose one."""
_MOST_SIGN_INS = 20
_MOST_AT_ONCE = 4

router = APIRouter()


@dataclass(eq=False)
class _Entry:
    """A sign-in at Plex. All that is secret in it is gone when it ends or expires."""

    id: str
    account: PlexAccount | None
    sign_in: SignIn | None
    expires_at: datetime
    asked_at: float
    timer: threading.Timer | None = None
    problem: ServerError | None = None
    choices: list[PlexChoice] | None = None
    expired: bool = False
    busy: threading.Lock = field(default_factory=threading.Lock)
    """Held while plex.tv is asked for it, or the chosen server is."""


class SignIns:
    """The sign-ins at Plex that are going on, one for each login session. They are only in memory."""

    def __init__(self, hosts: PlexHosts) -> None:
        self._hosts = hosts
        self._lock = threading.Lock()
        self._entries: dict[str, _Entry] = {}
        """By session, the oldest first."""

    def start(
        self, session: str, client_id: str, *, link: bool, is_signed_in: Callable[[], bool]
    ) -> PlexSignIn:
        account = PlexAccount(client_id, self._hosts)
        entry = _Entry(secrets.token_urlsafe(24), account, None, datetime.now(UTC), monotonic())
        # Before Plex is asked, so that signing out meanwhile ends this one too.
        with self._lock:
            self._drop(session)
            while len(self._entries) >= _MOST_SIGN_INS:
                self._drop(next(iter(self._entries)))
            self._entries[session] = entry
        try:
            if not is_signed_in():
                raise signed_out()
            found = account.start(link=link)
            with self._lock:
                if entry.expired:
                    raise changed_meanwhile()
                entry.sign_in = found
                self._expire_at(entry, found.expires_at)
        except BaseException:
            self.end_one(session, entry)
            raise
        return PlexSignIn(
            id=entry.id,
            window=found.window,
            code=found.code if link else None,
            expires_at=found.expires_at,
        )

    def get(self, session: str, id: str) -> _Entry:
        with self._lock:
            return self._current(session, id)

    def look(self, session: str, id: str) -> tuple[list[PlexChoice] | None, datetime]:
        """The servers, None while Plex has not given them, and until when. Both from one moment."""
        with self._lock:
            entry = self._current(session, id)
            return entry.choices, entry.expires_at

    def _current(self, session: str, id: str) -> _Entry:
        entry = self._entries.get(session)
        if entry is None or not secrets.compare_digest(entry.id.encode(), id.encode()):
            raise ApiError(404, "not_found", "This sign-in does not exist, or it was used already.")
        if entry.expired:
            raise ApiError(410, "expired", "The time to sign in is over. Start again.")
        return entry

    def ask(self, entry: _Entry) -> None:
        """Asks plex.tv, unless that was done a moment ago or is being done."""
        if not entry.busy.acquire(blocking=False):
            return
        try:
            account, waiting = entry.account, entry.sign_in
            if account is None or waiting is None:
                return
            if monotonic() - entry.asked_at < ASK_EVERY:
                if problem := entry.problem:
                    raise ServerError(problem.code, str(problem))
                return
            entry.asked_at, entry.problem = monotonic(), None
            try:
                choices = account.finish(waiting)
            except SignInExpired:
                self._expire(entry)
                return
            except ServerError as error:
                entry.problem = error
                raise
            if choices is not None:
                with self._lock:
                    if not entry.expired:
                        entry.account = entry.sign_in = None
                        entry.choices = choices
                        self._expire_at(entry, datetime.now(UTC) + timedelta(seconds=CHOOSE_WITHIN))
        finally:
            entry.busy.release()

    def end(self, session: str) -> None:
        with self._lock:
            self._drop(session)

    def end_one(self, session: str, entry: _Entry) -> None:
        """Leaves a later one of the same session alone."""
        with self._lock:
            if self._entries.get(session) is entry:
                self._drop(session)

    def end_all(self) -> None:
        with self._lock:
            for session in list(self._entries):
                self._drop(session)

    def _drop(self, session: str) -> None:
        if entry := self._entries.pop(session, None):
            self._clear(entry)

    def _expire(self, entry: _Entry) -> None:
        with self._lock:
            self._clear(entry)

    def _expire_at(self, entry: _Entry, time: datetime) -> None:
        if entry.timer:
            entry.timer.cancel()
        entry.expires_at = time
        # A forgotten sign-in must end too, though nobody asks for it again.
        entry.timer = threading.Timer((time - datetime.now(UTC)).total_seconds(), self._expire, [entry])
        entry.timer.daemon = True
        entry.timer.start()

    def _clear(self, entry: _Entry) -> None:
        entry.expired = True
        entry.account = entry.sign_in = entry.choices = entry.problem = None
        if entry.timer:
            entry.timer.cancel()


def _sign_ins(request: Request) -> Iterator[SignIns]:
    yield request.app.state.sign_ins


AskingPlex = Annotated[SignIns, Depends(_sign_ins, scope="function", max_concurrency=_MOST_AT_ONCE)]
"""For routes that wait for plex.tv, so that it cannot hold all threads."""

KnownSignIns = Annotated[SignIns, Depends(_sign_ins)]


@router.post("/servers/plex/sign-in", status_code=201)
def start_plex_sign_in(
    body: PlexSignInBody, request: Request, sign_ins: AskingPlex, sessions: FreeSessions
) -> PlexSignIn:
    def is_still_signed_in() -> bool:
        with sessions() as db:
            return is_signed_in(db, request.cookies.get(COOKIE))

    client_id = _client_id(sessions)
    with asking():
        return sign_ins.start(
            session_key(request), client_id, link=body.link, is_signed_in=is_still_signed_in
        )


@router.get("/servers/plex/sign-in/{id}")
def get_plex_sign_in(id: str, request: Request, sign_ins: AskingPlex) -> PlexSignInState:
    session = session_key(request)
    entry = sign_ins.get(session, id)
    problem = None
    try:
        sign_ins.ask(entry)
    except ServerError as error:
        problem = error
    # That it ended meanwhile matters more than the problem.
    choices, expires_at = sign_ins.look(session, id)
    if problem:
        raise cannot_ask(problem)
    return PlexSignInState(
        state="waiting" if choices is None else "ready",
        expires_at=expires_at,
        servers=[
            PlexServer(
                server_id=each.server_id, name=each.name, owned=each.owned, addresses=list(each.addresses)
            )
            for each in choices or ()
        ],
    )


@router.post("/servers/plex/choose")
def choose_plex_server(
    body: PlexChoose, request: Request, sign_ins: KnownSignIns, sessions: Sessions, worker: Background
) -> ServerItem:
    session = session_key(request)

    def must_go_on(db: Session) -> None:
        # The caller has the write lock, which signing out needs first.
        if not is_signed_in(db, request.cookies.get(COOKIE)):
            raise signed_out()
        sign_ins.get(session, body.sign_in)

    entry = sign_ins.get(session, body.sign_in)
    if not entry.busy.acquire(blocking=False):
        raise ApiError(409, "changed", "This sign-in is being used already. Try again.", retryable=True)
    try:
        # Another request may have used it up just before.
        choices, _ = sign_ins.look(session, body.sign_in)
        if choices is None:
            raise ApiError(409, "waiting", "Sign in at Plex first.", retryable=True)
        choice = next((each for each in choices if each.server_id == body.server_id), None)
        if choice is None:
            raise ApiError(422, "not_listed", "This server is not one of those of the account.")
        before = replaced_server(sessions, body.id)
        with asking():
            _must_be_confirmed(before, body, ServerKind.PLEX, choice.server_id)
            typed = meant_addresses(ServerKind.PLEX, body.address) if body.address else ()
            address, info = reach(choice, typed, within=ASK_LIMIT)
        found = Found(ServerKind.PLEX, address, choice.token, info)
        item = store_server(sessions, worker, found, before, confirm=body.confirm, check=must_go_on)
        sign_ins.end_one(session, entry)
        return item
    finally:
        entry.busy.release()


@router.post("/servers/sign-in")
def sign_in_with_password(body: UserSignIn, sessions: Sessions, worker: Background) -> ServerItem:
    before = replaced_server(sessions, body.id)
    end = monotonic() + ASK_LIMIT
    with asking():
        address, info = first_answer(
            meant_addresses(body.kind, body.address),
            lambda address, left: identify(body.kind, address, within=left),
            within=ASK_LIMIT,
        )
        _must_be_confirmed(before, body, body.kind, info.id)
        # Only at the one address, whatever comes of it: servers lock a user after a few wrong passwords.
        password = body.password.get_secret_value()
        token = sign_in(body.kind, address, body.username, password, within=end - monotonic())
        info = connect(body.kind, address, token, within=end - monotonic()).check()
    found = Found(body.kind, address, token, info)
    return store_server(sessions, worker, found, before, confirm=body.confirm)


def _must_be_confirmed(
    before: MediaServer | None, body: PlexChoose | UserSignIn, kind: ServerKind, id: str
) -> None:
    """Before the other server gets a password or token."""
    if before and not body.confirm and not is_server(before, kind, id):
        raise another_server()


def _client_id(sessions: sessionmaker[Session]) -> str:
    """How Plex tells this installation from others. Random, and made at the first sign-in."""
    name = "plex_client_id"
    known = select(Setting.value).where(Setting.name == name)
    with sessions() as db:
        if stored := db.scalar(known):
            return str(stored)
    with sessions.begin() as db:
        lock_writes(db)
        if stored := db.scalar(known):
            return str(stored)
        made = secrets.token_hex(16)
        db.add(Setting(name=name, value=made))
        return made
