import resource
import subprocess
import time
from pathlib import Path

import pytest

from submon.process import ToolTimeout, run_tool


def test_timeout_also_stops_programs_the_tool_started(tmp_path: Path) -> None:
    marker = tmp_path / "pid"
    with pytest.raises(ToolTimeout):
        run_tool(["sh", "-c", f"sleep 60 & echo $! > {marker}; wait"], timeout=0.5)
    time.sleep(0.2)
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", marker.read_text().strip()], capture_output=True, text=True
    )
    assert state.stdout.strip() in ("", "Z")


@pytest.mark.parametrize(
    ("hard", "expected"), [(resource.RLIM_INFINITY, 500_000_000), (300_000_000, 300_000_000)]
)
def test_the_memory_is_limited_without_raising_a_limit_that_is_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hard: int, expected: int
) -> None:
    monkeypatch.setattr(resource, "getrlimit", lambda _: (hard, hard))
    with (tmp_path / "out").open("w+b") as out:
        run_tool(["sh", "-c", "ulimit -H -d"], timeout=10, stdout=out, memory=500_000_000)
        out.seek(0)
        assert int(out.read()) == expected // 1024
