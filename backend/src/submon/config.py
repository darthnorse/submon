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

    @property
    def database(self) -> Path:
        return self.folder / "submon.db"

    @property
    def artwork(self) -> Path:
        return self.folder / "artwork"

    @property
    def backups(self) -> Path:
        return self.folder / "backups"


def load_config(*, read_port: bool = True) -> Config:
    """Commands that serve nothing pass read_port=False, so a bad port cannot stop them."""
    web = os.environ.get("SUBMON_WEB")
    return Config(
        folder=Path(os.environ.get("SUBMON_CONFIG") or "/config"),
        port=_port() if read_port else DEFAULT_PORT,
        web=Path(web) if web else None,
        media=Path(os.environ.get("SUBMON_MEDIA") or DEFAULT_MEDIA),
    )


def _port() -> int:
    value = os.environ.get("SUBMON_PORT") or str(DEFAULT_PORT)
    if not (value.isascii() and value.isdigit() and 0 < int(value) < 65536):
        raise ConfigError(f"submon: SUBMON_PORT must be a number from 1 to 65535, not '{value}'")
    return int(value)
