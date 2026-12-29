import os
import re
from contextlib import suppress
from dataclasses import dataclass, field
from ipaddress import ip_network
from pathlib import Path

DEFAULT_PORT = 8383
DEFAULT_MEDIA = Path("/media")


class ConfigError(SystemExit):
    """Ends the program with its message and no traceback."""


@dataclass(frozen=True)
class Config:
    folder: Path
    port: int
    web: Path | None
    media: Path = DEFAULT_MEDIA
    key_file: Path | None = None
    """Where the owner keeps the key for stored credentials, when it is not in the config folder."""
    opensubtitles_key: str | None = field(default=None, repr=False)
    """Names SubMon to OpenSubtitles.com. It is one for the app, not one for each user."""
    trusted_proxies: tuple[str, ...] = ()
    """Addresses and networks of proxies that say truly who their visitor is."""

    @property
    def database(self) -> Path:
        return self.folder / "submon.db"

    @property
    def artwork(self) -> Path:
        return self.folder / "artwork"

    @property
    def clips(self) -> Path:
        return self.folder / "clips"

    @property
    def journals(self) -> Path:
        return self.folder / "journals"

    @property
    def backups(self) -> Path:
        return self.folder / "backups"

    @property
    def key_path(self) -> Path:
        return self.key_file or self.folder / "secret.key"


def load_config(*, serving: bool = True) -> Config:
    """Commands that serve nothing pass serving=False, so a bad port or proxy cannot stop them."""
    web = os.environ.get("SUBMON_WEB")
    key_file = os.environ.get("SUBMON_KEY_FILE")
    return Config(
        folder=Path(os.environ.get("SUBMON_CONFIG") or "/config"),
        port=_port() if serving else DEFAULT_PORT,
        web=Path(web) if web else None,
        media=Path(os.environ.get("SUBMON_MEDIA") or DEFAULT_MEDIA),
        key_file=Path(key_file) if key_file else None,
        opensubtitles_key=_opensubtitles_key() if serving else None,
        trusted_proxies=_trusted_proxies() if serving else (),
    )


def _opensubtitles_key() -> str | None:
    """The one that was given, or else the one that a published image has in a file."""
    key = os.environ.get("SUBMON_OPENSUBTITLES_KEY", "").strip()
    built_in = os.environ.get("SUBMON_OPENSUBTITLES_KEY_FILE")
    if not key and built_in:
        with suppress(FileNotFoundError):
            key = Path(built_in).read_text(encoding="utf-8", errors="replace").strip()
    if not re.fullmatch(r"[!-~]*", key):
        # Without the value, which is a secret.
        raise ConfigError("submon: SUBMON_OPENSUBTITLES_KEY has characters that no key has")
    return key or None


def _port() -> int:
    value = os.environ.get("SUBMON_PORT") or str(DEFAULT_PORT)
    if not (value.isascii() and value.isdigit() and 0 < int(value) < 65536):
        raise ConfigError(f"submon: SUBMON_PORT must be a number from 1 to 65535, not '{value}'")
    return int(value)


def _trusted_proxies() -> tuple[str, ...]:
    # Uvicorn would take what is not valid for the name of a socket, and trust nobody without a word.
    value = os.environ.get("SUBMON_TRUSTED_PROXIES", "").strip()
    proxies = tuple(part.strip() for part in value.split(",")) if value else ()
    for proxy in proxies:
        try:
            ip_network(proxy)
        except ValueError:
            raise ConfigError(
                "submon: SUBMON_TRUSTED_PROXIES must be addresses or networks separated by commas, "
                f"such as 172.18.0.2 or 172.18.0.0/16, not '{proxy}'"
            ) from None
    return proxies
