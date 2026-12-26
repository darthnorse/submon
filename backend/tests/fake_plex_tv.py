"""plex.tv on this machine, as far as signing in needs it."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from fake_media_server import TOKEN, Asked, Reply
from submon.servers.plex_account import PlexHosts

ACCOUNT_TOKEN = "acc0unt-T0ken"  # noqa: S105
FIRST_PIN = 7316504921


@dataclass
class FakePin:
    code: str
    client: str
    token: str | None = None


def connection(uri: str, *, local: bool = True, relay: bool = False) -> dict[str, Any]:
    scheme, _, host = uri.partition("://")
    address, _, port = host.rpartition(":")
    return {
        "protocol": scheme,
        "address": address,
        "port": int(port),
        "uri": uri,
        "local": local,
        "relay": relay,
        "IPv6": False,
    }


def resource(
    *connections: dict[str, Any], id: str = "server-1", name: str = "Living room", **values: Any
) -> dict[str, Any]:
    return {
        "name": name,
        "product": "Plex Media Server",
        "clientIdentifier": id,
        "provides": "server",
        "accessToken": TOKEN,
        "owned": True,
        "sourceTitle": None,
        "httpsRequired": False,
        "presence": True,
        "connections": list(connections),
    } | values


@dataclass
class FakePlexTv:
    resources: list[Any] = field(default_factory=list)
    expires_in: object = 900
    pins: dict[str, FakePin] = field(default_factory=dict)
    replies: dict[str, Reply] = field(default_factory=dict)
    """Given instead of the usual answer, by the last part of the path, or `pin` for that of a PIN."""
    before: Callable[[Asked], None] = lambda asked: None
    asked: list[Asked] = field(default_factory=list)
    prefix: str = ""
    address: str = ""

    @property
    def hosts(self) -> PlexHosts:
        return PlexHosts(f"{self.address}/account", f"{self.address}/clients")

    def allow(self) -> None:
        """The owner signs in at Plex."""
        for pin in self.pins.values():
            pin.token = ACCOUNT_TOKEN

    def count(self, method: str, path: str) -> int:
        return sum(asked.method == method and path in asked.path for asked in self.asked)

    def answer(self, asked: Asked) -> Reply:
        self.before(asked)
        last = asked.path.rpartition("/")[2]
        if reply := self.replies.get("pin" if last in self.pins else last):
            return reply
        client = asked.headers.get("x-plex-client-identifier")
        if not client or asked.headers.get("accept") != "application/json":
            return Reply(400)
        if (asked.method, asked.path) == ("POST", "/account/api/v2/pins"):
            strong = asked.query.get("strong") == "true"
            id = str(FIRST_PIN + len(self.pins))
            self.pins[id] = FakePin("l0ngc0de" * 3 if strong else f"AB{len(self.pins):02}", client)
            return self._json(self._pin(id) | {"expiresIn": self.expires_in}, 201)
        if asked.method != "GET":
            return Reply(405)
        if asked.path.startswith("/account/api/v2/pins/"):
            if last not in self.pins or self.pins[last].client != client:
                return self._json({"errors": [{"code": 1020, "message": "Code not found"}]}, 404)
            return self._json(self._pin(last))
        if asked.path == "/clients/api/v2/resources":
            if asked.headers.get("x-plex-token") != ACCOUNT_TOKEN:
                return Reply(401)
            return self._json(self.resources)
        return Reply(404)

    def _pin(self, id: str) -> dict[str, Any]:
        pin = self.pins[id]
        return {"id": int(id), "code": pin.code, "authToken": pin.token}

    def _json(self, value: object, status: int = 200) -> Reply:
        return Reply(status, json.dumps(value).encode())
