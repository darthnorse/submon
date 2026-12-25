import json
from collections.abc import Callable, Iterator, Mapping
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

import requests
from urllib3.exceptions import HTTPError, ReadTimeoutError

from submon.servers.base import ErrorCode, ServerError, identifier, whole

PAGE_SIZE = 500
JSON_LIMIT = 64 * 1024 * 1024
IMAGE_LIMIT = 10 * 1024 * 1024
CONNECT_LIMIT = 10.0
SILENCE_LIMIT = 60.0
TIME_LIMIT = 180.0
"""For one whole answer, so that a server sending a byte at a time cannot hold a worker."""


def clean_token(token: str) -> str:
    token = token.strip()
    if not token or not all("!" <= character <= "~" and character not in '"\\' for character in token):
        raise ServerError("refused", "The token is empty or has characters no token contains.")
    return token


class Connection:
    """Reads from one media server. It can only send GET."""

    def __init__(self, address: str, sign_in: Mapping[str, str]) -> None:
        self.address = _clean_address(address)
        self._sign_in = sign_in
        self._session = requests.Session()
        # A netrc file on this machine would replace the sign-in header, and a proxy would see it.
        self._session.trust_env = False
        self._session.headers.update({"User-Agent": "SubMon", "Accept-Encoding": "gzip"})

    def __repr__(self) -> str:
        return f"Connection({self.address!r})"

    def json(
        self,
        path: str,
        query: Mapping[str, str | int] | None = None,
        *,
        signed: bool = True,
        otherwise: ErrorCode = "bad_answer",
    ) -> Any:
        """`otherwise` is the error for an answer that a server of the right kind would not give."""
        content = self._get(path, query, "application/json", JSON_LIMIT, signed, otherwise)
        try:
            return json.loads(content)
        except ValueError, RecursionError:
            raise ServerError(otherwise, f"{self.address} did not answer as expected.") from None

    def image(self, path: str, query: Mapping[str, str | int]) -> bytes:
        content = self._get(path, query, "image/jpeg, image/png, image/webp", IMAGE_LIMIT, True, "bad_answer")
        if not (
            content.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"))
            or (content.startswith(b"RIFF") and content[8:12] == b"WEBP")
        ):
            raise ServerError("bad_answer", f"{self.address} sent something that is not an image.")
        return content

    def _get(
        self,
        path: str,
        query: Mapping[str, str | int] | None,
        accept: str,
        limit: int,
        signed: bool,
        otherwise: ErrorCode,
    ) -> bytes:
        deadline = monotonic() + TIME_LIMIT
        headers = {"Accept": accept, **(self._sign_in if signed else {})}
        try:
            response = self._session.get(
                self.address + path,
                params=query,
                headers=headers,
                timeout=(CONNECT_LIMIT, SILENCE_LIMIT),
                allow_redirects=False,
                stream=True,
            )
        except requests.exceptions.SSLError:
            raise ServerError(
                "unreachable", f"The certificate of {self.address} could not be verified."
            ) from None
        except requests.exceptions.ReadTimeout:
            raise self._too_slow() from None
        except requests.exceptions.RequestException:
            raise ServerError("unreachable", f"{self.address} could not be reached.") from None
        with response:
            self._check_status(response.status_code, signed, otherwise)
            return self._read(response, limit, deadline)

    def _check_status(self, status: int, signed: bool, otherwise: ErrorCode) -> None:
        if status == 200:
            return
        if signed and status in (401, 403):
            raise ServerError("refused", f"{self.address} did not accept the token.")
        if status == 429 or status >= 500:
            raise ServerError("busy", f"{self.address} cannot answer now (status {status}).")
        if 300 <= status < 400:
            raise ServerError(otherwise, f"{self.address} sends visitors to another address. Enter that one.")
        raise ServerError(otherwise, f"{self.address} did not answer as expected (status {status}).")

    def _read(self, response: requests.Response, limit: int, deadline: float) -> bytes:
        content = bytearray()
        try:
            # iter_content waits until a whole chunk is there, however slowly it comes.
            while chunk := response.raw.read1(65536, decode_content=True):
                content += chunk
                if len(content) > limit:
                    raise ServerError("bad_answer", f"{self.address} sent more than SubMon accepts.")
                if monotonic() > deadline:
                    raise self._too_slow()
        except ReadTimeoutError:
            raise self._too_slow() from None
        except HTTPError:
            raise ServerError("bad_answer", f"{self.address} stopped in the middle of an answer.") from None
        return bytes(content)

    def _too_slow(self) -> ServerError:
        return ServerError("busy", f"{self.address} took too long to answer.")


def read_pages(
    fetch: Callable[[int], tuple[list[dict[str, Any]], object]], id_name: str
) -> Iterator[dict[str, Any]]:
    """Raises unless every item came exactly once: a missing one would look like a deleted one."""
    seen: set[str] = set()
    total: int | None = None
    while total is None or len(seen) < total:
        items, reported = fetch(len(seen))
        count = whole(reported)
        if count is None:
            raise ServerError("bad_answer", "The media server did not say how long its list is.")
        if total is not None and count != total:
            raise _changed()
        total = count
        if len(seen) + len(items) > total or (not items and len(seen) < total):
            raise ServerError("bad_answer", "The media server's list is not as long as it says.")
        for item in items:
            id = identifier(item.get(id_name))
            if id in seen:
                raise _changed()
            seen.add(id)
            yield item


def _changed() -> ServerError:
    return ServerError("bad_answer", "The media server's list changed while it was read.")


def _clean_address(address: str) -> str:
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
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"
