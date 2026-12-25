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
