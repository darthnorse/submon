"""Requests to subtitle sites, with limits on time, size and where they lead."""

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from functools import partial
from ipaddress import ip_address, ip_network
from typing import Any
from urllib.parse import urljoin, urlsplit
from weakref import WeakSet

import requests
import urllib3
from requests.adapters import HTTPAdapter

from submon.logs import hide_requests_with
from submon.providers.base import FailureKind, ProviderFailure

USER_AGENT = "SubMon v0.1"
MAX_RESPONSE_BYTES = 20_000_000
MAX_REDIRECTS = 5
MATCHING_LIMIT = 5.0
"""Seconds for reading the names of all results of a search. Real ones take a few milliseconds each."""
EXPIRED = (401, 403, 404, 410)
_NAT64 = ip_network("64:ff9b::/96")

ALLOWANCE_USED = (406, 407)
_KINDS = {
    401: FailureKind.AUTH,
    403: FailureKind.AUTH,
    408: FailureKind.TRANSIENT,
    423: FailureKind.TRANSIENT,
    429: FailureKind.RATE_LIMIT,
    **dict.fromkeys(ALLOWANCE_USED, FailureKind.RATE_LIMIT),
}


# SubDL wants the key in the address.
hide_requests_with("api_key=")


class _Adapter(HTTPAdapter):
    """Remembers its connections, so that another thread can end a request that takes too long."""

    def __init__(self) -> None:
        self._connections: WeakSet[Any] = WeakSet()
        self._adding = threading.Lock()
        super().__init__()

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        self._remember_connections(self.poolmanager)

    def proxy_manager_for(self, *args: Any, **kwargs: Any) -> Any:
        manager = super().proxy_manager_for(*args, **kwargs)
        self._remember_connections(manager)
        return manager

    def hang_up(self) -> None:
        with self._adding:
            for connection in self._connections:
                with suppress(OSError, AttributeError):
                    connection.sock.shutdown(socket.SHUT_RDWR)

    def _remember_connections(self, manager: Any) -> None:
        pools = {"http": urllib3.HTTPConnectionPool, "https": urllib3.HTTPSConnectionPool}
        manager.pool_classes_by_scheme = {name: partial(self._pool, kind) for name, kind in pools.items()}

    def _pool(self, kind: Any, *args: Any, **kwargs: Any) -> Any:
        pool = kind(*args, **kwargs)
        pool.ConnectionCls = partial(self._connection, pool.ConnectionCls)
        return pool

    def _connection(self, kind: Any, *args: Any, **kwargs: Any) -> Any:
        connection = kind(*args, **kwargs)
        with self._adding:
            self._connections.add(connection)
        return connection


class Session(requests.Session):
    """Raises failures itself, because some Subliminal providers turn them into empty results."""

    def __init__(
        self,
        provider: str,
        *,
        for_files: bool = False,
        has_login: bool = True,
        also_not_found: tuple[int, ...] = (),
    ) -> None:
        super().__init__()
        self.headers["User-Agent"] = USER_AGENT
        self.adapter = _Adapter()
        for scheme in ("http://", "https://"):
            self.mount(scheme, self.adapter)
        self.provider = provider
        self.for_files = for_files
        self.has_login = has_login
        self.not_found = (404, *also_not_found)
        self.deadline = 0.0
        self.status: int | None = None

    def request(self, method: str | bytes, url: str | bytes, *args: Any, **kwargs: Any) -> requests.Response:
        """Follows redirects itself: requests would skip the address, size and time checks on the way."""
        address, self.status = str(url), None
        for _ in range(MAX_REDIRECTS + 1):
            if self.for_files:
                self._require_public(address)
            response = self._send(str(method), address, *args, **kwargs)
            if not response.is_redirect:
                is_own = urlsplit(address)[:2] == urlsplit(str(url))[:2]
                return self._checked(response, has_login=self.has_login and is_own)
            kwargs.pop("params", None)
            address = self._next_address(str(method), response)
        raise self.failure(FailureKind.PERMANENT, "redirected too many times")

    def get_redirect_target(self, resp: requests.Response) -> None:
        """Stops requests from reading a redirect's whole body, which it does even when not following it."""

    def failure(self, kind: FailureKind, what: str, retry_after: float | None = None) -> ProviderFailure:
        return ProviderFailure(kind, f"{self.provider} {what}", retry_after=retry_after)

    def _send(self, method: str, url: str, *args: Any, **kwargs: Any) -> requests.Response:
        self.status = None
        kwargs.update(stream=True, timeout=self._left(), allow_redirects=False)
        try:
            with self._time_limit(), super().request(method, url, *args, **kwargs) as response:
                response._content = self._read(response)
        except requests.RequestException, urllib3.exceptions.HTTPError:
            raise self.failure(FailureKind.TRANSIENT, "could not be reached") from None
        # An answer that was cut off can look complete.
        self._left()
        return response

    @contextmanager
    def _time_limit(self) -> Iterator[None]:
        """Python only limits the wait for each byte, so a slow server could hold a request for hours."""
        done = threading.Event()

        def watch(wait: float) -> None:
            while not done.wait(wait):
                self.adapter.hang_up()
                wait = 0.1

        threading.Thread(target=watch, args=(self._left(),), daemon=True).start()
        try:
            yield
        finally:
            done.set()

    def _require_public(self, address: str) -> None:
        """The provider chooses the address, which must not lead into the owner's network."""
        unsafe = self.failure(FailureKind.PERMANENT, "gave an unsafe download address")
        try:
            # As requests itself reads it, so that both see the same host.
            place = urllib3.util.parse_url(requests.Request("GET", address).prepare().url or "")
        except requests.RequestException, urllib3.exceptions.HTTPError:
            raise unsafe from None
        host = (place.host or "").strip("[]")
        if place.scheme != "https" or place.auth or place.port not in (None, 443) or not host:
            raise unsafe
        try:
            found = addresses_of(host)
        except OSError, UnicodeError:
            raise self.failure(FailureKind.TRANSIENT, "could not be reached") from None
        if not found or not all(map(_is_public, found)):
            raise unsafe

    def _next_address(self, method: str, response: requests.Response) -> str:
        """Only a file may come from another host: API requests carry the app key and the login. Where a file
        may come from is for `_require_public`."""
        old = response.url
        new = urljoin(old, response.headers["Location"])
        same_place = urlsplit(old)[:2] == urlsplit(new)[:2]
        if not self.for_files and not (same_place and method == "GET"):
            raise self.failure(FailureKind.PERMANENT, "redirected to an unsafe address")
        return new

    def _checked(self, response: requests.Response, *, has_login: bool) -> requests.Response:
        self.status = response.status_code
        if self.status >= 400 and self.status not in self.not_found:
            default = FailureKind.TRANSIENT if self.status >= 500 else FailureKind.PERMANENT
            kind = _KINDS.get(self.status, default)
            # Without a login, as on another host, a refusal means that the link expired.
            if kind is FailureKind.AUTH and not has_login:
                kind = FailureKind.TRANSIENT
            raise self.failure(kind, f"answered {self.status}", _retry_after(response))
        return response

    def _left(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise self.failure(FailureKind.TRANSIENT, "timed out")
        return left

    def _read(self, response: requests.Response) -> bytes:
        content = bytearray()
        while chunk := response.raw.read1(65536, decode_content=True):
            content += chunk
            if len(content) > MAX_RESPONSE_BYTES:
                raise self.failure(FailureKind.PERMANENT, "sent too much data")
        return bytes(content)


class WebAdapter:
    """What the adapters have in common. One thing at a time is asked of a site."""

    files_need_login = False
    """Then each request for a file is made as the user, and may count as a download."""

    def __init__(self, id: str, *, also_not_found: tuple[int, ...] = ()) -> None:
        self.id = id
        self._lock = threading.Lock()
        self._api = Session(id, also_not_found=also_not_found)
        self._files = Session(id, for_files=True, has_login=self.files_need_login)

    @contextmanager
    def _call(self, timeout: float) -> Iterator[None]:
        deadline = time.monotonic() + timeout
        if not self._lock.acquire(timeout=timeout):
            raise self._api.failure(FailureKind.TRANSIENT, "is busy with another request")
        self._api.deadline = self._files.deadline = deadline
        try:
            yield
        except ProviderFailure:
            raise
        except Exception as error:
            what = f"gave an answer SubMon does not understand ({type(error).__name__})"
            raise self._api.failure(FailureKind.PERMANENT, what) from None
        finally:
            self._lock.release()

    def _until_matched(self) -> float:
        """When to stop reading the names of results. One can take most of a second, and the search has to
        end in time."""
        return min(time.monotonic() + MATCHING_LIMIT, self._api.deadline - 1)

    def _read(self, link: str) -> bytes:
        try:
            response = self._files.get(link)
        except ProviderFailure as failure:
            expired = self._files.status in EXPIRED
            may_count = self.files_need_login
            if failure.kind is not FailureKind.TRANSIENT or expired or may_count or failure.retry_after:
                raise
            response = self._files.get(link)
        if response.status_code == 404 or not response.content:
            raise self._api.failure(FailureKind.PERMANENT, "sent no subtitle")
        if response.headers.get("Content-Type", "").startswith("text/html"):
            raise self._api.failure(FailureKind.TRANSIENT, "sent a web page instead of a subtitle")
        return response.content


def addresses_of(host: str) -> set[str]:
    return {str(found[4][0]) for found in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}


def _is_public(text: str) -> bool:
    address = ip_address(text)
    if address in _NAT64:
        address = ip_address(int(address) & 0xFFFFFFFF)
    return address.is_global and not address.is_multicast


def _retry_after(response: requests.Response) -> float | None:
    header = response.headers.get("Retry-After", "")
    try:
        if header:
            return float(header) if header.isdecimal() else seconds_until(parsedate_to_datetime(header))
        said = response.json()
        if "retryAfterSeconds" in said:
            return max(0.0, float(said["retryAfterSeconds"]))
        return seconds_until(moment(said["reset_time_utc"]))
    except ValueError, KeyError, TypeError:
        return None


def moment(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def now() -> datetime:
    return datetime.now(UTC)


def seconds_until(moment: datetime) -> float:
    return max(0.0, (moment - now()).total_seconds())
