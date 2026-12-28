import json
import math
import ssl
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from time import monotonic
from typing import Any, Literal
from urllib.parse import urljoin, urlsplit

import requests
from urllib3.exceptions import HTTPError, ReadTimeoutError

from submon.kinds import MediaKind
from submon.servers.base import (
    ErrorCode,
    Library,
    ServerError,
    Size,
    UntrustedCertificate,
    identifier,
    image_ending,
    whole,
)

PAGE_SIZE = 500
MOST_ITEMS = 1_000_000
SAMPLE_PAGES = 5
SAMPLE_PAGE_SIZE = 100
JSON_LIMIT = 64 * 1024 * 1024
IMAGE_LIMIT = 5 * 1024 * 1024
CONNECT_LIMIT = 10.0
SILENCE_LIMIT = 60.0
TIME_LIMIT = 180.0
"""For one whole answer, so that a server sending a byte at a time cannot hold a worker."""


_USUAL_PORTS = {"http": ":80", "https": ":443"}


class NotFound(ServerError):
    """The server does not have this address."""


class Garbled(ServerError):
    """The answer did not arrive whole, or is not of the form that was asked for. It says nothing of what was
    asked about."""


class Moved(ServerError):
    """The server sends visitors to another address."""

    def __init__(self, code: ErrorCode, address: str, path: str, location: str | None) -> None:
        super().__init__(code, f"{address} sends visitors to another address. Enter that one.")
        self.address = address
        self.to = _same_question(address, path, location) if location else None
        """That address, when the same question can be asked there, and not such as a page to sign in."""


def _same_question(address: str, path: str, location: str) -> str | None:
    if not location.isprintable():
        return None
    try:
        parts = urlsplit(urljoin(address + path, location))
        if parts.query or parts.fragment or not parts.path.endswith(path):
            return None
        return clean_address(f"{parts.scheme}://{parts.netloc}{parts.path.removesuffix(path)}")
    except ValueError, ServerError:
        return None


def clean_token(token: str) -> str:
    token = token.strip()
    if not token or not all("!" <= character <= "~" and character not in '"\\' for character in token):
        raise ServerError("refused", "The token is empty or has characters no token contains.")
    return token


class _Session(requests.Session):
    """Leaves redirects alone. Without this, requests reads a redirect's whole body and address on its own."""

    def get_redirect_target(self, resp: requests.Response) -> None:
        return None


def open_session() -> requests.Session:
    session = _Session()
    # A netrc file on this machine would replace the sign-in header, and a proxy would see it.
    session.trust_env = False
    session.headers.update({"User-Agent": "SubMon", "Accept-Encoding": "gzip"})
    return session


class Connection:
    """Reads from one media server. It can only send GET."""

    def __init__(self, address: str, sign_in: Mapping[str, str], within: float | None = None) -> None:
        self.address = clean_address(address)
        self._sign_in = sign_in
        self._end = math.inf if within is None else monotonic() + within
        self._session = open_session()

    def __repr__(self) -> str:
        return f"Connection({self.address!r})"

    @contextmanager
    def at_most(self, seconds: float) -> Iterator[None]:
        """What is asked meanwhile ends by then, or earlier when the connection does."""
        end = self._end
        self._end = min(end, monotonic() + seconds)
        try:
            yield
        finally:
            self._end = end

    def json(
        self,
        path: str,
        query: Mapping[str, str | int] | None = None,
        *,
        signed: bool = True,
        otherwise: ErrorCode = "bad_answer",
    ) -> Any:
        """`otherwise` is the error for an answer that a server of the right kind would not give."""
        return self.json_and_headers(path, query, signed=signed, otherwise=otherwise)[0]

    def json_and_headers(
        self,
        path: str,
        query: Mapping[str, str | int] | None = None,
        *,
        signed: bool = True,
        otherwise: ErrorCode = "bad_answer",
    ) -> tuple[Any, Mapping[str, str]]:
        content, headers = self._get(path, query, "application/json", JSON_LIMIT, signed, otherwise)
        return read_json(self.address, content, otherwise), headers

    def image(
        self, path: str, query: Mapping[str, str | int] | None = None, *, ordinary: str | None = None
    ) -> bytes:
        """`ordinary` is an address any valid token can read, to tell a refused image from a refused token."""
        accept = "image/jpeg, image/png, image/webp"
        try:
            content, _ = self._get(path, query, accept, IMAGE_LIMIT, True, "bad_answer")
        except ServerError as error:
            if error.code != "refused" or ordinary is None:
                raise
            self.json(ordinary)
            raise ServerError("bad_answer", f"{self.address} did not give an image it listed.") from None
        image_ending(content)
        return content

    def file(self, path: str, query: Mapping[str, str | int] | None = None, *, limit: int) -> bytes:
        return self._get(path, query, "*/*", limit, True, "bad_answer")[0]

    def _get(
        self,
        path: str,
        query: Mapping[str, str | int] | None,
        accept: str,
        limit: int,
        signed: bool,
        otherwise: ErrorCode,
    ) -> tuple[bytes, Mapping[str, str]]:
        return exchange(
            self._session,
            "GET",
            self.address,
            path,
            query=query,
            headers={"Accept": accept, **(self._sign_in if signed else {})},
            limit=limit,
            end=self._end,
            refusal="did not accept the token" if signed else None,
            otherwise=otherwise,
        )


def exchange(
    session: requests.Session,
    method: Literal["GET", "POST"],
    address: str,
    path: str,
    *,
    query: Mapping[str, str | int] | None = None,
    headers: Mapping[str, str],
    body: Mapping[str, str] | None = None,
    limit: int = JSON_LIMIT,
    end: float,
    refusal: str | None,
    otherwise: ErrorCode = "bad_answer",
) -> tuple[bytes, Mapping[str, str]]:
    """One request and its whole answer. Only signing in may POST; all else goes through `Connection`.

    `refusal` says what a 401 or 403 means, None that it means nothing special."""
    deadline = min(monotonic() + TIME_LIMIT, end)
    left = deadline - monotonic()
    if left <= 0:
        raise _too_slow(address)
    try:
        response = session.request(
            method,
            address + path,
            params=query,
            headers=headers,
            json=body,
            timeout=(min(CONNECT_LIMIT, left), min(SILENCE_LIMIT, left)),
            allow_redirects=False,
            stream=True,
        )
    except requests.exceptions.ReadTimeout:
        raise _too_slow(address) from None
    # urllib3 has an error of its own for a name that cannot exist, which requests lets through.
    except (requests.exceptions.RequestException, HTTPError) as error:
        if _is_about_the_certificate(error):
            raise UntrustedCertificate(address) from None
        raise ServerError("unreachable", f"{address} could not be reached.") from None
    with response:
        if 300 <= response.status_code < 400:
            raise Moved(otherwise, address, path, response.headers.get("location"))
        _check_status(address, response.status_code, refusal, otherwise)
        return _read(address, response, limit, deadline), response.headers


def _is_about_the_certificate(error: BaseException | None) -> bool:
    """A port that does not speak TLS gives an SSLError too."""
    while error and not isinstance(error, ssl.SSLCertVerificationError):
        error = error.__cause__ or error.__context__
    return error is not None


def read_json(address: str, content: bytes, otherwise: ErrorCode = "bad_answer") -> Any:
    try:
        return json.loads(content)
    except ValueError, RecursionError:
        raise Garbled(otherwise, f"{address} did not answer as expected.") from None


def _check_status(address: str, status: int, refusal: str | None, otherwise: ErrorCode) -> None:
    if status in (200, 201):
        return
    if refusal and status in (401, 403):
        raise ServerError("refused", f"{address} {refusal}.")
    if status == 429 or status >= 500:
        raise ServerError("busy", f"{address} cannot answer now (status {status}).")
    error = NotFound if status == 404 else ServerError
    raise error(otherwise, f"{address} did not answer as expected (status {status}).")


def _read(address: str, response: requests.Response, limit: int, deadline: float) -> bytes:
    content = bytearray()
    try:
        # iter_content waits until a whole chunk is there, however slowly it comes.
        while chunk := response.raw.read1(65536, decode_content=True):
            content += chunk
            if len(content) > limit:
                raise ServerError("bad_answer", f"{address} sent more than SubMon accepts.")
            if monotonic() > deadline:
                raise _too_slow(address)
    except ReadTimeoutError:
        raise _too_slow(address) from None
    except HTTPError:
        raise Garbled("bad_answer", f"{address} stopped in the middle of an answer.") from None
    return bytes(content)


def _too_slow(address: str) -> ServerError:
    return ServerError("busy", f"{address} took too long to answer.")


type Fetch = Callable[[int, int], tuple[list[dict[str, Any]], object]]
"""Takes a start and a size. Gives those items and the length of the whole list."""


def read_list[T](fetch: Fetch, id_name: str, convert: Callable[[dict[str, Any]], T]) -> tuple[list[T], int]:
    """Reads a list to its end. Also gives how many items the server counts but does not list.

    Some servers miscount for good, so a second reading tells that from a list that was changing.
    """
    items, total = _read_once(fetch, id_name, convert)
    if len(items) != total:
        again, total_again = _read_once(fetch, id_name, lambda item: None)
        if total_again != total or again.keys() != items.keys():
            raise _changed()
        if not items:
            raise ServerError("bad_answer", "The media server counts items but shows none of them.")
    return list(items.values()), max(0, total - len(items))


def read_size(library: Library, titles: Fetch, episodes: Fetch) -> Size | None:
    count = _read_total(titles)
    if library.kind == MediaKind.MOVIE:
        return None if count is None else Size(count, None)
    parts = None if count is None else _read_total(episodes)
    return None if count is None or parts is None else Size(count, parts)


def _read_total(fetch: Fetch) -> int | None:
    # Not a page of none: Emby gives a total of 0 with an empty page.
    page, total = fetch(0, 1)
    count = whole(total)
    if count is None or count > MOST_ITEMS or count < len(page) or (count and not page):
        return None
    return count


def read_spread(fetch: Fetch) -> Iterator[list[dict[str, Any]]]:
    """All items, some twice, in the order that `MediaServer.sample_files` promises."""
    page, total = fetch(0, SAMPLE_PAGE_SIZE)
    count = whole(total) or 0
    if count > MOST_ITEMS:
        raise _too_long()
    yield page
    begin = len(page)
    if count > SAMPLE_PAGES * SAMPLE_PAGE_SIZE:
        begin, step = 0, count // SAMPLE_PAGES
        for start in range(step, step * SAMPLE_PAGES, step):
            yield fetch(start, SAMPLE_PAGE_SIZE)[0]
    parts = range(begin, count, PAGE_SIZE)
    digits = len(parts).bit_length()
    # Counting with the binary digits reversed goes back and forth in ever smaller steps.
    for number in sorted(range(len(parts)), key=lambda number: f"{number:0{digits}b}"[::-1]):
        start, end = parts[number], min(parts[number] + PAGE_SIZE, count)
        while start < end:
            page = fetch(start, end - start)[0]
            yield page
            # The server may give fewer than asked for, or leave a whole page out.
            start += len(page) or SAMPLE_PAGE_SIZE
    # The total may be too low. A server that ignores the start would give the same page for ever.
    start, last = max(count, begin), page
    while (page := fetch(start, PAGE_SIZE)[0]) and page != last:
        yield page
        start, last = start + len(page), page
        if start > MOST_ITEMS:
            raise _too_long()


def _read_once[T](
    fetch: Fetch, id_name: str, convert: Callable[[dict[str, Any]], T]
) -> tuple[dict[str, T], int]:
    items: dict[str, T] = {}
    total: int | None = None
    start, step = 0, 1
    while True:
        page, reported = fetch(start, PAGE_SIZE)
        count = whole(reported)
        # Emby gives a total of 0 with an empty page after the end.
        if total is None or page or (start < total and count != 0):
            if count is None or count > MOST_ITEMS:
                raise ServerError("bad_answer", "The media server did not say how long its list is.")
            if total is not None and count != total:
                raise _changed()
            total = count
        known = len(items)
        for item in page:
            id = identifier(item.get(id_name))
            if id not in items:
                items[id] = convert(item)
        if len(items) > MOST_ITEMS:
            raise _too_long()
        # The total may be too low, so the end is where nothing new comes after it.
        if start >= total and len(items) == known:
            return items, total
        # The server may give fewer items than asked for, or leave some out. The next page starts after as
        # many as came, so none is missed, though some may come twice. When a whole page is left out, its
        # length is unknown: the steps then grow, so that a total far too high costs few requests.
        step = len(page) or step
        start += step
        if not page:
            step *= 2


def _too_long() -> ServerError:
    return ServerError("bad_answer", "The media server's list is longer than SubMon accepts.")


def _changed() -> ServerError:
    return ServerError("bad_answer", "The media server's list changed while it was read.")


def clean_address(address: str) -> str:
    """The form in which an address is stored. Raises ServerError when it cannot be one."""
    try:
        parts = urlsplit(address.strip())
        usable = parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
    except ValueError:
        usable = False
    if not usable or any(character.isspace() for character in parts.netloc):
        raise ServerError("unreachable", "The address must look like http://192.168.1.10:8096.")
    if "@" in parts.netloc:
        raise ServerError("unreachable", "The address must not contain a user name or password.")
    # A copied address may carry a token after the path.
    host = parts.netloc.lower().removesuffix(":").removesuffix(_USUAL_PORTS[parts.scheme])
    return f"{parts.scheme}://{host}{parts.path.rstrip('/')}"


def plain_forms(address: str) -> set[str]:
    """What an encrypted address could be without encryption: the same host and port, and port 80 for 443.

    An untrusted certificate rules these out, for the address that showed it and for the one that led there.
    Whoever is in between could otherwise get the token in the clear."""
    parts = urlsplit(address)
    if parts.scheme != "https":
        return set()
    ports = ("",) if parts.port else ("", ":443")
    return {clean_address(f"http://{parts.netloc}{port}{parts.path}") for port in ports}
