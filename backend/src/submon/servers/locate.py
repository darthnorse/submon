"""Where a media server is, when it sends visitors to another address."""

import math
from time import monotonic
from urllib.parse import urlsplit

from submon.kinds import ServerKind
from submon.servers.base import ServerError, ServerInfo, UntrustedCertificate, identify
from submon.servers.http import Moved, clean_address

_MOST_HOPS = 3


def locate(
    kind: ServerKind, address: str, *, within: float | None = None, same_host: bool = False
) -> tuple[str, ServerInfo]:
    """The address that answers in the end, and what the server there says of itself. Raises ServerError.

    Nothing secret is sent, so a password or token can go to that address, and to none before it. With
    `same_host` the server may only change from http to https, and no other host is asked anything."""
    end = math.inf if within is None else monotonic() + within
    passed = [clean_address(address)]
    while True:
        here = passed[-1]
        try:
            return here, identify(kind, here, within=end - monotonic())
        except UntrustedCertificate as error:
            error.redirected = len(passed) > 1
            raise
        except Moved as error:
            if error.to is None:
                raise
            if here.startswith("https:") and error.to.startswith("http:"):
                problem = "sends visitors to an address without encryption, where SubMon does not follow."
            elif error.to in passed:
                problem = "sends visitors in a circle."
            elif same_host and not _only_encrypts(passed[0], error.to):
                raise
            elif len(passed) > _MOST_HOPS:
                problem = "is one of too many addresses that each send visitors on to another."
            else:
                passed.append(error.to)
                continue
            raise ServerError(error.code, f"{here} {problem}") from None


def _only_encrypts(old: str, new: str) -> bool:
    before, after = urlsplit(old), urlsplit(new)
    return (before.scheme, after.scheme) == ("http", "https") and before.hostname == after.hostname
