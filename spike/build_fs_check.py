"""Pack the real file operations and the check into one program that needs only Python 3.14."""

import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
BACKEND = HERE.parent / "backend"
PACKAGE = BACKEND / "src" / "submon"
# A fixed date makes equal code give an equal file, so a test can compare the published one.
DATE = (2026, 1, 1, 0, 0, 0)


def main() -> None:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "fs_check.pyz"
    members = {"__main__.py": HERE / "fs_check_main.py"}
    members |= {f"submon/{name}": PACKAGE / name for name in ("__init__.py", "extensions.py")}
    members["crash_child.py"] = BACKEND / "tests" / "crash_child.py"
    members |= {f"submon/files/{path.name}": path for path in sorted((PACKAGE / "files").glob("*.py"))}
    with zipfile.ZipFile(target, "w") as archive:
        for name, path in members.items():
            archive.writestr(zipfile.ZipInfo(name, DATE), path.read_bytes())


if __name__ == "__main__":
    main()
