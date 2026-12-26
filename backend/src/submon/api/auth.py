import hashlib
import hmac
import math
import re
import secrets
import threading
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Address, ip_address, ip_network
from time import monotonic

from fastapi import APIRouter, Request, Response
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from submon.api.errors import ApiError
from submon.api.schemas import PasswordBody, SessionState
from submon.api.service import Database
from submon.db.engine import lock_writes
from submon.db.models import Account, LoginSession

COOKIE = "submon_session"
SHORTEST, LONGEST = 10, 1024
PASSWORD_RULE = f"The password needs {SHORTEST} to {LONGEST:,} characters."

_SESSION_STAYS = timedelta(days=30)
_FREE_ATTEMPTS = 5
_DELAY = 30.0
_MOST_ADDRESSES = 1000
HOST = r"(\[[0-9a-f:.]+\]|[^\s\[\]:/\\?#@]+)(?::([0-9]{1,5}))?"
"""The name or address, and the port."""
HOST_HEADER = re.compile(HOST, re.IGNORECASE)
_HOME_ENDINGS = (".local", ".lan", ".home", ".internal", ".home.arpa")

# The first choice of OWASP's Password Storage Cheat Sheet, read in December 2026: 128 MiB for each password.
_N, _R, _P = 2**17, 8, 1
_hashing = threading.BoundedSemaphore(2)

router = APIRouter()


def has_right_length(password: str) -> bool:
    return SHORTEST <= len(password) <= LONGEST


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${_key(password, salt, _N, _R, _P).hex()}"


def is_password(password: str, stored: str) -> bool:
    _, n, r, p, salt, key = stored.split("$")
    if len(password) > LONGEST:
        return False
    return hmac.compare_digest(
        _key(password, bytes.fromhex(salt), int(n), int(r), int(p)), bytes.fromhex(key)
    )


def _key(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    # Systems differ in how they send a letter with an accent.
    content = unicodedata.normalize("NFC", password).encode()
    with _hashing:
        return hashlib.scrypt(content, salt=salt, n=n, r=r, p=p, maxmem=256 * n * r, dklen=32)


class Attempts:
    """Wrong passwords of each client. After five there is one attempt every 30 seconds."""

    def __init__(self, clock: Callable[[], float] = monotonic, *, most: int = _MOST_ADDRESSES) -> None:
        self._clock = clock
        self._most = most
        self._lock = threading.Lock()
        self._found: dict[str, tuple[int, float]] = {}
        """How many, and when the last one was, with the oldest first."""

    def __len__(self) -> int:
        return len(self._found)

    def begin(self, address: str) -> None:
        """Counts as wrong until `clear`, so that attempts at the same time do not get around the limit."""
        address = _device(address)
        with self._lock:
            count, last = self._found.get(address, (0, 0.0))
            wait = last + _DELAY - self._clock()
            if count >= _FREE_ATTEMPTS and wait > 0:
                raise ApiError(
                    429,
                    "too_many_attempts",
                    "Too many wrong passwords. Wait half a minute.",
                    retryable=True,
                    headers={"Retry-After": str(math.ceil(wait))},
                )
            self._found.pop(address, None)
            if len(self._found) >= self._most:
                self._forget_one()
            self._found[address] = count + 1, self._clock()

    def clear(self, address: str) -> None:
        with self._lock:
            self._found.pop(_device(address), None)

    def _forget_one(self) -> None:
        # One that is delayed goes last, or many addresses could free it.
        free = (address for address, (count, _) in self._found.items() if count < _FREE_ATTEMPTS)
        del self._found[next(free, next(iter(self._found)))]


def _device(address: str) -> str:
    """One device can use every IPv6 address of its /64 network."""
    try:
        found = ip_address(address.partition("%")[0])
    except ValueError:
        return address
    if isinstance(found, IPv4Address):
        return address
    if found.ipv4_mapped:
        return str(found.ipv4_mapped)
    return str(ip_network((found, 64), strict=False))


def is_signed_in(db: Session, token: str | None) -> bool:
    if token is None:
        return False
    valid = LoginSession.token_hash == _hashed(token), LoginSession.expires > datetime.now(UTC)
    return db.scalar(select(LoginSession.id).where(*valid)) is not None


def session_key(request: Request) -> str:
    """Names the login session, as what else belongs to it can be kept under."""
    return _hashed(request.cookies.get(COOKIE, ""))


def signed_out() -> ApiError:
    return ApiError(401, "signed_out", "Sign in first.")


def replace_password(db: Session, password_hash: str) -> None:
    """Ends all sessions too."""
    lock_writes(db)
    db.scalars(select(Account)).one().password_hash = password_hash
    db.execute(delete(LoginSession))


@router.get("/session")
def get_session(request: Request, db: Database) -> SessionState:
    if is_signed_in(db, request.cookies.get(COOKIE)):
        return SessionState(state="signed_in")
    return SessionState(state="setup" if _stored_password(db) is None else "signed_out")


@router.post("/setup")
def set_up(body: PasswordBody, request: Request, response: Response, db: Database) -> SessionState:
    taken = ApiError(409, "already_set_up", "A password is set already. Sign in with it.")
    if _stored_password(db) is not None:
        raise taken
    # Another website can have its own name lead to SubMon. Its page then passes the check of the origin, and
    # could set the password before the owner does.
    if not _is_at_home(request.headers["host"]):
        raise ApiError(
            403,
            "setup_not_here",
            "For the first setup, open SubMon by its IP address, such as http://192.168.1.10:8383.",
        )
    password = body.password.get_secret_value()
    if not has_right_length(password):
        raise ApiError(422, "password_length", PASSWORD_RULE)
    db.add(Account(id=1, password_hash=hash_password(password)))
    try:
        db.flush()
    except IntegrityError:
        raise taken from None
    return _sign_in(db, request, response)


def _is_at_home(host: str) -> bool:
    """Whether it is an address, or a name that nobody can register."""
    found = HOST_HEADER.fullmatch(host)
    if not found:
        return False
    name = found[1].strip("[]").lower().removesuffix(".")
    try:
        ip_address(name)
    except ValueError:
        return "." not in name or name.endswith(_HOME_ENDINGS)
    return True


@router.post("/login")
def log_in(body: PasswordBody, request: Request, response: Response, db: Database) -> SessionState:
    stored = _stored_password(db)
    if stored is None:
        raise ApiError(409, "not_set_up", "No password is set yet. Open the setup page.")
    wrong = ApiError(401, "wrong_password", "The password is not right.")
    attempts: Attempts = request.app.state.attempts
    address = request.client.host if request.client else ""
    attempts.begin(address)
    if not is_password(body.password.get_secret_value(), stored):
        raise wrong
    attempts.clear(address)
    lock_writes(db)
    # `submon reset-password` may have ended all sessions meanwhile.
    if _stored_password(db) != stored:
        raise wrong
    return _sign_in(db, request, response)


@router.post("/logout")
def log_out(request: Request, response: Response, db: Database) -> SessionState:
    if token := request.cookies.get(COOKIE):
        db.execute(delete(LoginSession).where(LoginSession.token_hash == _hashed(token)))
    # Only then does a sign-in at Plex that is just starting see that the session is gone.
    db.commit()
    request.app.state.sign_ins.end(session_key(request))
    _set_cookie(request, response, "", timedelta())
    return SessionState(state="signed_out")


def _sign_in(db: Session, request: Request, response: Response) -> SessionState:
    now = datetime.now(UTC)
    db.execute(delete(LoginSession).where(LoginSession.expires <= now))
    token = secrets.token_urlsafe(32)
    db.add(LoginSession(token_hash=_hashed(token), expires=now + _SESSION_STAYS))
    _set_cookie(request, response, token, _SESSION_STAYS)
    return SessionState(state="signed_in")


def _set_cookie(request: Request, response: Response, token: str, stays: timedelta) -> None:
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(stays.total_seconds()),
        httponly=True,
        samesite="strict",
        # What the browser sees. A proxy in between may speak HTTP to SubMon.
        secure=request.headers["origin"].lower().startswith("https:"),
    )


def _stored_password(db: Session) -> str | None:
    return db.scalar(select(Account.password_hash))


def _hashed(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
