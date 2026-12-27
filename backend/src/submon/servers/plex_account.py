"""Signing in at plex.tv, which gives the servers of an account with a token for each."""

import logging
import re
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic
from typing import Any, Literal
from urllib.parse import urlencode

from submon.kinds import ServerKind
from submon.servers.base import (
    ServerError,
    ServerInfo,
    UntrustedCertificate,
    connect,
    identifier,
    most_telling,
    rows,
    text,
    whole,
)
from submon.servers.http import (
    Moved,
    NotFound,
    clean_address,
    exchange,
    open_session,
    plain_forms,
    read_json,
)
from submon.servers.locate import locate, only_encrypts

_WINDOW = "https://app.plex.tv/auth"
_PINS = "/api/v2/pins"
_ASK_LIMIT = 10.0
"""Seconds for the requests to plex.tv together, each time it is asked."""
_USUAL_LIFE, _LONGEST_LIFE = 900, 1800
_MOST_ADDRESSES = 32
_MOMENT = 1.0
"""Seconds that better addresses get to answer too, after the first one did."""
_PATIENCE = 5.0
"""Seconds that the encrypted ones get before a plain one is taken, which is then stored for good. Looking
up the name of an encrypted one can take more than a moment the first time."""

_log = logging.getLogger(__name__)


class _WithoutPins(logging.Filter):
    """The address of a PIN is as good as a password until the owner has chosen a server."""

    def filter(self, record: logging.LogRecord) -> bool:
        return f"{_PINS}/" not in record.getMessage()


logging.getLogger("urllib3.connectionpool").addFilter(_WithoutPins())


@dataclass(frozen=True)
class PlexHosts:
    account: str = "https://plex.tv"
    resources: str = "https://clients.plex.tv"


class SignInExpired(Exception):
    pass


@dataclass(frozen=True)
class SignIn:
    id: str = field(repr=False)
    """Plex's own. With it anyone can fetch the token, so it stays on the server."""
    code: str = field(repr=False)
    window: str | None = field(repr=False)
    """The address to open. None for a code to type at plex.tv/link."""
    expires_at: datetime


@dataclass(frozen=True)
class PlexChoice:
    name: str
    server_id: str
    addresses: tuple[str, ...]
    """The best first."""
    encrypted_only: bool
    """The server requires encryption, or Plex did not say."""
    owned: bool
    token: str = field(repr=False)
    plain_forms: Mapping[str, str] = field(default_factory=dict)
    """For an encrypted address, the plain one of the same host and port when their names differ."""


class PlexAccount:
    """One sign-in. It keeps the account's token for as long as it exists itself."""

    def __init__(self, client_id: str, hosts: PlexHosts) -> None:
        self._client_id = client_id
        self._hosts = hosts
        self._token: str | None = None

    def start(self, *, link: bool) -> SignIn:
        end = monotonic() + _ASK_LIMIT
        query = {} if link else {"strong": "true"}
        answer = self._ask("POST", self._hosts.account, _PINS, end=end, query=query)
        pin = answer if isinstance(answer, dict) else {}
        id, code = identifier(pin.get("id")), text(pin.get("code"))
        if code is None or not re.fullmatch(r"[\w-]+", id):
            raise ServerError("bad_answer", "Plex did not give a code to sign in with.")
        seconds = min(whole(pin.get("expiresIn"), least=1) or _USUAL_LIFE, _LONGEST_LIFE)
        window = {"clientID": self._client_id, "code": code, "context[device][product]": "SubMon"}
        return SignIn(
            id=id,
            code=code,
            window=None if link else f"{_WINDOW}#?{urlencode(window)}",
            expires_at=datetime.now(UTC) + timedelta(seconds=seconds),
        )

    def finish(self, sign_in: SignIn) -> list[PlexChoice] | None:
        """None while the owner has not signed in yet. Raises SignInExpired and ServerError."""
        end = monotonic() + _ASK_LIMIT
        if self._token is None:
            try:
                pin = self._ask("GET", self._hosts.account, f"{_PINS}/{sign_in.id}", end=end)
            except NotFound:
                raise SignInExpired from None
            if not isinstance(pin, dict):
                raise ServerError("bad_answer", "Plex did not answer as expected.")
            self._token = text(pin.get("authToken"))
            if self._token is None:
                return None
        answer = self._ask(
            "GET",
            self._hosts.resources,
            "/api/v2/resources",
            end=end,
            query={"includeHttps": "1", "includeRelay": "1"},
            token=self._token,
        )
        if not isinstance(answer, list):
            raise ServerError("bad_answer", "Plex did not list the servers.")
        choices = []
        for resource in rows({"servers": answer}, "servers"):
            provides = (text(resource.get("provides")) or "").split(",")
            if "server" in provides and (id := text(resource.get("clientIdentifier"))):
                try:
                    choices.append(_choice(id, resource))
                except ServerError as error:
                    _log.warning("A server that Plex lists was left out: %s", error)
        return choices

    def _ask(
        self,
        method: Literal["GET", "POST"],
        host: str,
        path: str,
        *,
        end: float,
        query: Mapping[str, str] | None = None,
        token: str | None = None,
    ) -> Any:
        headers = {
            "Accept": "application/json",
            "X-Plex-Product": "SubMon",
            "X-Plex-Version": version("submon"),
            "X-Plex-Client-Identifier": self._client_id,
        }
        if token is not None:
            headers["X-Plex-Token"] = token
        refusal = "did not accept the sign-in. Start again"
        with open_session() as session:
            content, _ = exchange(
                session, method, host, path, query=query, headers=headers, end=end, refusal=refusal
            )
        return read_json(host, content)


def reach(choice: PlexChoice, typed: Sequence[str] = (), *, within: float) -> tuple[str, ServerInfo]:
    """The best address at which the chosen server works, of those that Plex lists or that the owner typed.

    All are asked at once who they are, without the token, because most of those that Plex lists may never
    answer. Each may send SubMon on to another address. The token then goes to one after another, until one
    works or refuses it. The encrypted ones of `typed` must come first.

    A certificate that cannot be verified rules out the plain forms of its address and of the one that led
    there. Where a server requires encryption, a plain address is believed only when it leads to https on its
    own host or to one that Plex lists: anybody in between could name another, and a server's id is no
    secret."""
    if not choice.owned:
        raise ServerError(
            "not_administrator",
            "Somebody else owns this server. Plex shows where its files are only to its owner.",
        )
    begin = monotonic()
    end = begin + within
    addresses = (tuple(typed) or choice.addresses)[:_MOST_ADDRESSES]
    answers: SimpleQueue[tuple[int, str | ServerError]] = SimpleQueue()

    def may_follow(here: str, to: str) -> bool:
        believed = not choice.encrypted_only or not _is_plain(here)
        return believed or only_encrypts(here, to) or to in choice.addresses

    def ask(rank: int) -> None:
        try:
            address, info = locate(
                ServerKind.PLEX, addresses[rank], within=end - monotonic(), may_follow=may_follow
            )
            _must_be(choice, address, info)
            if choice.encrypted_only and _is_plain(address):
                raise _needs_encryption()
        except Moved as error:
            refused = choice.encrypted_only and _is_plain(error.address)
            answers.put((rank, _needs_encryption() if refused else error))
        except ServerError as error:
            answers.put((rank, error))
        except Exception as error:
            _log.error("An address of a Plex server could not be asked", exc_info=error)
            answers.put((rank, ServerError("unreachable", f"{addresses[rank]} could not be asked.")))
        else:
            answers.put((rank, address))

    for rank in range(len(addresses)):
        Thread(target=ask, args=(rank,), name="plex-address", daemon=True).start()
    asked, right = set(range(len(addresses))), set[int]()
    located: dict[int, str] = {}
    ruled_out = set[str]()
    moment = end
    failed: list[ServerError] = []
    others: list[ServerError] = []

    def rule_out(rank: int, error: ServerError) -> None:
        if not isinstance(error, UntrustedCertificate):
            return
        if typed:
            failed.append(error)
        for address in (addresses[rank], error.address):
            ruled_out.update(plain_forms(address))
            if listed := choice.plain_forms.get(address):
                ruled_out.add(listed)
        asked.difference_update([rank for rank in asked if addresses[rank] in ruled_out])
        right.difference_update([rank for rank in right if ruled_out & {addresses[rank], located[rank]}])

    while asked or right:
        best = min(right, default=None)
        better = [addresses[rank] for rank in asked if best is not None and rank < best]
        until = end
        if best is not None:
            waits_for_encryption = _is_plain(located[best]) and not all(map(_is_plain, better))
            until = min(end, begin + _PATIENCE) if waits_for_encryption else moment
            if not better:
                until = monotonic()
        try:
            # Also when the time is over: a better one may have answered while another was checked.
            rank, answer = answers.get(timeout=max(0.0, until - monotonic()))
        except Empty:
            if best is None:
                break
        else:
            if rank not in asked:
                continue
            asked.remove(rank)
            if isinstance(answer, ServerError):
                others.append(answer)
                rule_out(rank, answer)
            elif answer not in ruled_out:
                located[rank] = answer
                if not right:
                    moment = min(end, monotonic() + _MOMENT)
                right.add(rank)
            continue
        right.remove(best)
        share = (end - monotonic()) / (1 + len(right) + bool(asked))
        try:
            server = connect(ServerKind.PLEX, located[best], choice.token, within=share)
            return located[best], _must_be(choice, located[best], server.check())
        except ServerError as error:
            rule_out(best, error)
            failed.append(error)
            if error.code == "refused":
                break
    # What other machines answer at the addresses that Plex lists tells the owner nothing.
    if problems := failed or (others if typed else []):
        raise most_telling(problems, encrypted_only=choice.encrypted_only)
    raise ServerError(
        "unreachable", "This server could not be reached. Enter the address at which SubMon can reach it."
    )


def _needs_encryption() -> ServerError:
    return ServerError(
        "encryption_required",
        "This server only allows encrypted connections. Enter an address with https://.",
    )


def _is_plain(address: str) -> bool:
    return address.startswith("http:")


def _must_be(choice: PlexChoice, address: str, info: ServerInfo) -> ServerInfo:
    if info.id != choice.server_id:
        raise ServerError("wrong_server", f"The server at {address} is not the one you chose.")
    return info


def _choice(id: str, resource: Mapping[str, Any]) -> PlexChoice:
    encrypted_only = resource.get("httpsRequired") is not False
    addresses, plain_forms = _addresses(rows(resource, "connections"), encrypted_only=encrypted_only)
    return PlexChoice(
        name=text(resource.get("name")) or "Plex",
        server_id=id,
        addresses=addresses,
        encrypted_only=encrypted_only,
        owned=resource.get("owned") is True,
        token=text(resource.get("accessToken")) or "",
        plain_forms=plain_forms,
    )


def _addresses(
    connections: Sequence[Mapping[str, Any]], *, encrypted_only: bool
) -> tuple[tuple[str, ...], dict[str, str]]:
    """Local ones first and relays last, and in each group the encrypted ones before the plain ones. Also
    gives the plain forms of the encrypted ones."""
    found: dict[str, tuple[bool, bool, bool]] = {}
    plain_forms = {}
    for each in connections:
        relay, local = each.get("relay") is True, each.get("local") is True
        uri, plain = _cleaned(text(each.get("uri"))), None
        host, port = text(each.get("address")), whole(each.get("port"), least=1)
        if host and port:
            plain = _cleaned(f"http://{f'[{host}]' if ':' in host else host}:{port}")
        if uri and plain and not _is_plain(uri):
            plain_forms[uri] = plain
        # The name in the encrypted address may not resolve at home. Across the internet, the token is not
        # sent in the clear just because the encrypted address did not answer.
        for address in (uri, plain if local and not relay else None):
            if address and not (encrypted_only and _is_plain(address)):
                found.setdefault(address, (relay, not local, _is_plain(address)))
    return tuple(sorted(found, key=found.__getitem__)), plain_forms


def _cleaned(address: str | None) -> str | None:
    with suppress(ServerError):
        return clean_address(address or "")
    return None
