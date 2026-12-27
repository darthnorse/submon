"""Collects the licence texts of all installed Python packages. Fails when one has none.

licenses.py <licence of SubMon> <folder to make>
"""

import re
import shutil
import sys
from importlib.metadata import Distribution, distributions
from pathlib import Path

NAME = re.compile(r"licen[cs]e|copying|notice|authors", re.IGNORECASE)
MISSING = {
    # The package leaves its text out. Of the licences it offers, this is the one that is used.
    "faust-cchardet": Path("/usr/share/common-licenses/MPL-1.1"),
}


def texts(package: Distribution) -> list[Path]:
    code = (".py", ".pyc")
    return [
        Path(str(file.locate()))
        for file in package.files or ()
        if NAME.search(file.name) and file.suffix not in code
    ]


def main() -> None:
    own, folder = map(Path, sys.argv[1:])
    folder.mkdir()
    shutil.copy(own, folder)
    given = MISSING | {"submon": own}
    for package in distributions():
        found = texts(package) or [given[package.name]]
        target = folder / "python" / f"{package.name}-{package.version}"
        target.mkdir(parents=True)
        for number, file in enumerate(found):
            # Several of numpy's have the same name.
            shutil.copyfile(file, target / (f"{number}-{file.name}" if len(found) > 1 else file.name))
        source = f"https://pypi.org/project/{package.name}/{package.version}/"
        (target / "source.txt").write_text(f"{source}\n")


main()
