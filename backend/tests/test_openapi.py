"""The schema from which the types of the web app are made."""

import json
import re
import subprocess
import sys
from pathlib import Path

from submon.api.openapi import schema


def test_the_schema_needs_no_server_and_no_database() -> None:
    command = [sys.executable, "-W", "error", "-m", "submon.api.openapi"]
    printed = subprocess.run(command, check=True, capture_output=True, text=True, timeout=60, env={})
    schema = json.loads(printed.stdout)
    assert printed.stderr == ""
    assert {"/api/v1/session", "/api/v1/roots/{id}/accept"} <= schema["paths"].keys()
    for path, methods in schema["paths"].items():
        for method, operation in methods.items():
            answer = operation["responses"]["default"]["content"]["application/json"]["schema"]
            assert answer == {"$ref": "#/components/schemas/ErrorBody"}, (method, path)


def test_the_web_app_lets_pick_as_many_titles_as_the_api_takes() -> None:
    picks = Path(__file__).parents[2] / "frontend/src/components/picks.ts"
    found = re.search(r"MOST_PICKED = ([\d_]+);", picks.read_text())
    assert found
    titles = json.loads(schema())["components"]["schemas"]["PickPreviewBody"]["properties"]["titles"]
    assert [each["maxItems"] for each in titles["anyOf"] if "maxItems" in each] == [int(found[1])]
