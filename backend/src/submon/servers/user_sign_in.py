"""Signing in to Jellyfin or Emby with a user name and password, for a token of SubMon's own."""

import math
import secrets
from time import monotonic
from typing import Literal

from submon.kinds import ServerKind
from submon.servers.base import ServerError, identify, text
from submon.servers.http import clean_address, clean_token, exchange, open_session, read_json
from submon.servers.jellyfin import client_values

type WithUsers = Literal[ServerKind.JELLYFIN, ServerKind.EMBY]

_SCHEMES: dict[ServerKind, str] = {ServerKind.JELLYFIN: "MediaBrowser", ServerKind.EMBY: "Emby"}


def sign_in(
    kind: WithUsers, address: str, username: str, password: str, *, within: float | None = None
) -> str:
    """The token. Raises ServerError: `refused` when the server does not let this user in, and
    `not_administrator` for one who may not see everything."""
    end = math.inf if within is None else monotonic() + within
    address = clean_address(address)
    # Another kind of server must never receive the password.
    identify(kind, address, within=within)
    # Jellyfin ends the earlier sign-in of the same user and device, which may be the one in use.
    device = client_values(f"submon-{secrets.token_hex(16)}")
    with open_session() as session:
        # The only request to a media server that is not a GET.
        content, _ = exchange(
            session,
            "POST",
            address,
            "/Users/AuthenticateByName",
            headers={"Accept": "application/json", "Authorization": f"{_SCHEMES[kind]} {device}"},
            body={"Username": username, "Pw": password},
            end=end,
            refusal="did not accept this user name and password, or does not let this user sign in",
        )
    answer = read_json(address, content)
    user = answer.get("User") if isinstance(answer, dict) else None
    policy = user.get("Policy") if isinstance(user, dict) else None
    token = text(answer.get("AccessToken")) if isinstance(answer, dict) else None
    if not isinstance(policy, dict) or token is None:
        raise ServerError("bad_answer", f"{address} did not answer as expected.")
    if policy.get("IsAdministrator") is not True or policy.get("EnableAllFolders") is not True:
        raise ServerError(
            "not_administrator",
            "Sign in as an administrator with access to all libraries. Others do not see every file.",
        )
    return clean_token(token)
