import struct
from typing import BinaryIO

_END = 64 * 1024


def fingerprint(video: BinaryIO, size: int) -> str | None:
    """The hash by which OpenSubtitles.com knows a file: its size and the numbers in its first and last 64 KB,
    added up. None for a file in which these would overlap."""
    if size < 2 * _END:
        return None
    first = video.read(_END)
    video.seek(size - _END)
    ends = first + video.read(_END)
    if len(ends) != 2 * _END:
        return None
    return f"{(size + sum(struct.unpack(f'<{len(ends) // 8}Q', ends))) % 2**64:016x}"
