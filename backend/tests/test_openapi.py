"""The schema from which the types of the web app are made."""

import json
import subprocess
import sys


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
