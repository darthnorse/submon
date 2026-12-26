import os
from dataclasses import dataclass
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

    @property
    def database(self) -> Path:
        return self.folder / "submon.db"

    @property
    def artwork(self) -> Path:
        return self.folder / "artwork"

    @property
    def backups(self) -> Path:
        return self.folder / "backups"

    @property
    def key_path(self) -> Path:
        return self.key_file or self.folder / "secret.key"


def load_config(*, read_port: bool = True) -> Config:
    """Commands that serve nothing pass read_port=False, so a bad port cannot stop them."""
    web = os.environ.get("SUBMON_WEB")
    key_file = os.environ.get("SUBMON_KEY_FILE")
    return Config(
        folder=Path(os.environ.get("SUBMON_CONFIG") or "/config"),
        port=_port() if read_port else DEFAULT_PORT,
        web=Path(web) if web else None,
        media=Path(os.environ.get("SUBMON_MEDIA") or DEFAULT_MEDIA),
        key_file=Path(key_file) if key_file else None,
    )


def _port() -> int:
    value = os.environ.get("SUBMON_PORT") or str(DEFAULT_PORT)
    if not (value.isascii() and value.isdigit() and 0 < int(value) < 65536):
        raise ConfigError(f"submon: SUBMON_PORT must be a number from 1 to 65535, not '{value}'")
    return int(value)
