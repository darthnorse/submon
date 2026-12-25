import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    folder: Path
    port: int
    web: Path | None

    @property
    def database(self) -> Path:
        return self.folder / "submon.db"

    @property
    def backups(self) -> Path:
        return self.folder / "backups"


def load_config() -> Config:
    web = os.environ.get("SUBMON_WEB")
    return Config(
        folder=Path(os.environ.get("SUBMON_CONFIG") or "/config"),
        port=int(os.environ.get("SUBMON_PORT") or 8383),
        web=Path(web) if web else None,
    )
