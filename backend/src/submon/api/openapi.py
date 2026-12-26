"""Prints the OpenAPI schema, from which the web app's types are made. SubMon has no address for it."""

import json
from pathlib import Path

from submon.api.app import create_app
from submon.config import DEFAULT_PORT, Config


def schema() -> str:
    """Nothing is started, so the folder is never looked at."""
    app = create_app(Config(folder=Path("/config"), port=DEFAULT_PORT, web=None), worker=False)
    return json.dumps(app.openapi(), indent=2, ensure_ascii=False)


if __name__ == "__main__":
    print(schema())
