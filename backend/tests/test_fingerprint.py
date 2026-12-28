"""The hash by which OpenSubtitles.com knows a file. Each expected one is worked out here by hand."""

import errno
import os
import re
from io import BytesIO
from pathlib import Path

import pytest

from submon.downloads.fingerprint import fingerprint
from submon.library.walk import NotAsSeen, open_seen

BLOCK = 65_536


def hash_of(content: bytes) -> str | None:
    return fingerprint(BytesIO(content), len(content))


def numbers(*values: int) -> bytes:
    """A block that begins with these, each in 8 bytes, the lowest first. All others are 0."""
    return b"".join(value.to_bytes(8, "little") for value in values).ljust(BLOCK, b"\0")


def test_it_adds_up_the_size_and_both_ends() -> None:
    # 131,072 is 0x20000.
    assert hash_of(numbers() + numbers()) == "0000000000020000"
    assert hash_of(numbers(1, 2) + numbers(0x100)) == "0000000000020103"


def test_what_is_between_the_ends_does_not_count() -> None:
    # 131,075 is 0x20003, and the last block does not begin at a multiple of 8.
    assert hash_of(numbers(5) + b"\xff\xff\xff" + numbers(6)) == "000000000002000e"


def test_it_keeps_the_last_64_bits() -> None:
    # The highest number is one less than 2 to the power of 64, so that adding it takes 1 away.
    assert hash_of(numbers(2**64 - 1) + numbers()) == "000000000001ffff"
    assert hash_of(numbers(2**63) + numbers(2**63 - 1)) == "000000000001ffff"


def test_a_file_whose_ends_overlap_has_none() -> None:
    assert hash_of(b"\1" * (2 * BLOCK - 1)) is None
    assert hash_of(b"") is None


def test_only_the_file_that_a_scan_saw_is_read(tmp_path: Path) -> None:
    (tmp_path / "Films").mkdir()
    video = tmp_path / "Films" / "a.mkv"
    video.write_bytes(numbers() + numbers())
    status = video.stat()

    def read(name: bytes = b"Films/a.mkv", size: int = status.st_size) -> str | None:
        with open_seen(os.fsencode(tmp_path), name, size, status.st_mtime_ns) as file:
            return fingerprint(file, size)

    assert read() == "0000000000020000"
    with pytest.raises(NotAsSeen):
        read(size=5)
    (tmp_path / "Films" / "link.mkv").symlink_to(video)
    (tmp_path / "Linked").symlink_to(tmp_path / "Films")
    refusals = {
        b"Films/link.mkv": errno.ELOOP,
        b"Linked/a.mkv": errno.ELOOP,
        b"Films/gone.mkv": errno.ENOENT,
    }
    for name, why in refusals.items():
        with pytest.raises(OSError, match=re.escape(os.strerror(why))):
            read(name)
    os.utime(video, ns=(0, 0))
    with pytest.raises(NotAsSeen):
        read()
