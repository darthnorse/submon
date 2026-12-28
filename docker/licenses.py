"""Collects the licence texts of all installed Python packages and of the libraries inside them.

licenses.py <licence of SubMon> <folder to make>

It fails when a package has no text, or contains compiled code that nothing here accounts for.
"""

import hashlib
import io
import json
import platform
import re
import sys
import tarfile
import time
import tomllib
from functools import cache
from importlib.metadata import Distribution, distributions
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.request import urlopen

NAME = re.compile(r"licen[cs]e|copying|copyright|notice|authors", re.IGNORECASE)
CODE = {".c", ".pm", ".py", ".pyc", ".rs"}
RUST = re.compile(rb"/rustc/([0-9a-f]{40})/")
KNOWN = tomllib.loads(Path(__file__).with_suffix(".toml").read_text())

# Compiled, but of their own code only, or with the texts of what they contain in the wheel itself.
COMPLETE = {"charset-normalizer", "markupsafe", "numpy", "sqlalchemy"}

# What Rust's library links into a program for Linux.
RUST_CRATES = {
    *("addr2line", "adler2", "cfg-if", "foldhash", "gimli", "hashbrown", "libc", "memchr"),
    *("miniz_oxide", "object", "rustc-demangle", "rustc-literal-escaper"),
}

# Listed by a wheel, but only used on Windows or in WebAssembly.
NOT_ON_LINUX = {"python3-dll-a", "wit-bindgen-rt"}


def is_license(name: str) -> bool:
    path = PurePosixPath(name)
    return bool(NAME.search(path.name)) and path.suffix not in CODE


@cache
def fetch(url: str, sha256: str) -> bytes:
    for wait in (2, 10, 0):
        try:
            with urlopen(url, timeout=60) as answer:  # noqa: S310
                content: bytes = answer.read()
            break
        except OSError:
            if not wait:
                raise
            time.sleep(wait)
    if hashlib.sha256(content).hexdigest() != sha256:
        raise SystemExit(f"{url} is not the file with the checksum {sha256}")
    return content


def from_archive(url: str, sha256: str) -> dict[str, bytes]:
    found = {}
    with tarfile.open(fileobj=io.BytesIO(fetch(url, sha256))) as archive:
        for member in archive:
            name = member.name.partition("/")[2]
            if member.isfile() and is_license(name) and "test" not in name:
                found[name] = archive.extractfile(member).read()  # type: ignore[union-attr]
    return found


def below(folder: Path, name: str) -> Path:
    if PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts:
        raise SystemExit(f"This leads out of its folder: {name}")
    return folder / name


def write(folder: Path, files: dict[str, bytes]) -> None:
    for name, content in files.items():
        target = below(folder, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def write_known(folder: Path, entries: dict[str, dict[str, str]]) -> None:
    for name, source in entries.items():
        write(folder, {name: fetch(**source)})


def write_crate(folder: Path, name: str, version: str, sha256: str) -> None:
    crate = f"{name}-{version}"
    target = below(folder, crate)
    found = from_archive(f"https://static.crates.io/crates/{name}/{crate}.crate", sha256)
    if not found and crate not in KNOWN["crates"]:
        raise SystemExit(f"{crate} has no licence text. Write where it is into licenses.toml")
    write(target, found)
    write_known(target, KNOWN["crates"].get(crate, {}))


def write_rust(folder: Path, commit: str) -> None:
    if commit not in KNOWN["rust"]:
        raise SystemExit(f"Write the texts of Rust's commit {commit} into licenses.toml")
    entries = dict(KNOWN["rust"][commit])
    lock = tomllib.loads(fetch(**entries.pop("library/Cargo.lock")).decode())
    write_known(folder, entries)
    for crate in lock["package"]:
        if crate["name"] in RUST_CRATES:
            write_crate(folder, crate["name"], crate["version"], crate["checksum"])


def write_components(folder: Path, package: Distribution) -> bool:
    """The parts that the wheel lists itself, with their checksums. False if none of them says anything
    about what is in it."""
    lists = [file for file in package.files or () if "sboms" in file.parts and file.suffix == ".json"]
    parts: list[dict[str, Any]] = [
        part for file in lists for part in json.loads(file.read_text())["components"]
    ]
    accounted = False
    for part in parts:
        name, version = part["name"], part["version"]
        address, _, download = part["purl"].partition("?download_url=")
        # `excluded` was only used to build. A file:// address is the project's own source.
        if part.get("scope") == "excluded" or download.startswith("file://") or name in NOT_ON_LINUX:
            continue
        [sha256] = [each["content"] for each in part["hashes"] if each["alg"] == "SHA-256"]
        if address.startswith("pkg:cargo/"):
            write_crate(folder, name, version, sha256)
        elif found := from_archive(download, sha256):
            write(below(folder, f"{name}-{version}"), found)
        else:
            raise SystemExit(f"{name} {version} in {package.name} has no licence text")
        accounted = True
    return accounted


def write_bundled(folder: Path, package: Distribution) -> None:
    compiled = [file for file in package.files or () if ".so" in file.suffixes]
    name = package.name.lower()
    known = KNOWN["wheels"].get(name, {}).get(package.version, {})
    write_known(folder, known)
    listed = write_components(folder, package)
    if compiled and not (known or listed or name in COMPLETE):
        raise SystemExit(f"What does {package.name} {package.version} contain? Write it into licenses.toml")
    for file in compiled:
        for commit in set(RUST.findall(file.read_binary())):
            write_rust(folder / "rust", commit.decode())


def write_package(folder: Path, package: Distribution, own: dict[str, bytes]) -> None:
    found = [file for file in package.files or () if is_license(file.name)]
    if package.name == "submon":
        write(folder, own)
    elif not found and package.name.lower() not in KNOWN["wheels"]:
        raise SystemExit(f"{package.name} has no licence text")
    for number, file in enumerate(found):
        # Several of numpy's have the same name.
        write(folder, {f"{number}-{file.name}" if len(found) > 1 else file.name: file.read_binary()})
    write_bundled(folder / "bundled", package)
    (folder / "source.txt").write_text(f"https://pypi.org/project/{package.name}/{package.version}/\n")


def main() -> None:
    own, folder = map(Path, sys.argv[1:])
    text = own.read_bytes()
    write(folder, {"LICENSE": text, "README": Path(__file__).with_name("licenses.txt").read_bytes()})
    version = platform.python_version()
    if version not in KNOWN["python"]:
        raise SystemExit(f"Write the texts of Python {version} into licenses.toml")
    write_known(folder / "python-contains", KNOWN["python"][version])
    for package in distributions():
        write_package(folder / "python" / f"{package.name}-{package.version}", package, {"LICENSE": text})
    # pip comes with the image of Python, outside the environment of SubMon.
    [pip] = distributions(
        name="pip", path=[f"{sys.base_prefix}/lib/python3.{sys.version_info.minor}/site-packages"]
    )
    for file in pip.files or ():
        name = str(file).partition(".dist-info/licenses/")[2]
        if name:
            write(folder / f"pip-{pip.version}", {name: file.read_binary()})


if __name__ == "__main__":
    main()
