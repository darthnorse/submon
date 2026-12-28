"""Where a video has speech. Run as a process of its own, so that it can be stopped and its memory is freed.

The network is Silero VAD 6 (MIT, see silero.LICENSE), run by numpy instead of a runtime of its own.
"""

import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

SAMPLES = 16_000
STEP = 512
"""Samples for which there is one answer, 32 ms."""
_BEFORE = 64
_PIECE = 1875
"""Steps, one minute. Pieces are heard side by side, as numpy is slow for one step at a time."""
_LEAD = 125
"""Steps heard before each piece and thrown away, 4 s: the network remembers what came before."""
_TOGETHER = 8

type _Numbers = NDArray[np.float32]


class Listener:
    def __init__(self) -> None:
        with np.load(Path(__file__).with_name("silero.npz")) as saved:
            self._w: dict[str, _Numbers] = {name: saved[name] for name in saved.files}

    def hear(self, pieces: _Numbers) -> _Numbers:
        """How likely each step has speech, for pieces of the same length. Each step comes with the
        `_BEFORE` samples before it."""
        count, steps, _ = pieces.shape
        inner = np.empty((count, steps, 512), np.float32)
        # One piece at a time, as this is where the memory goes.
        for n, piece in enumerate(pieces):
            inner[n] = self._encode(piece) @ self._w["lstm_input"].T + self._w["lstm_bias"]
        memory = np.zeros((count, 128), np.float32)
        cell = np.zeros_like(memory)
        said = np.empty((count, steps), np.float32)
        back = self._w["lstm_memory"].T
        for n in range(steps):
            into, out, forget, new = np.split(inner[:, n] + memory @ back, 4, axis=1)
            cell = _sigmoid(forget) * cell + _sigmoid(into) * np.tanh(new)
            memory = _sigmoid(out) * np.tanh(cell)
            said[:, n] = np.maximum(memory, 0) @ self._w["last_weight"]
        return _sigmoid(said + self._w["last_bias"])

    def _encode(self, steps: _Numbers) -> _Numbers:
        padded = np.pad(steps, ((0, 0), (0, 64)), mode="reflect")
        frames = np.lib.stride_tricks.sliding_window_view(padded, 256, axis=1)[:, ::128]
        waves = frames @ self._w["waves"].T
        half = waves.shape[2] // 2
        x = np.sqrt(waves[..., :half] ** 2 + waves[..., half:] ** 2)
        for n, stride in enumerate((1, 2, 2, 1)):
            x = self._convolve(x, n, stride)
        return x[:, 0]

    def _convolve(self, x: _Numbers, n: int, stride: int) -> _Numbers:
        padded = np.pad(x, ((0, 0), (1, 1), (0, 0)))
        near = np.lib.stride_tricks.sliding_window_view(padded, 3, axis=1)[:, ::stride]
        weight = self._w[f"weight{n}"]
        flat = near.reshape(*near.shape[:2], -1) @ weight.reshape(len(weight), -1).T
        return np.maximum(flat + self._w[f"bias{n}"], 0)


def _sigmoid(x: _Numbers) -> _Numbers:
    result: _Numbers = 1 / (1 + np.exp(-x))
    return result


def listen(blocks: Iterator[bytes]) -> _Numbers:
    """`blocks` hold 16-bit samples, `_TOGETHER` pieces in each but the last."""
    listener = Listener()
    before = np.zeros(_LEAD * STEP + _BEFORE, np.float32)
    heard = []
    for block in blocks:
        samples = np.frombuffer(block[: len(block) // 2 * 2], np.int16).astype(np.float32) / 32768
        steps = -(-len(samples) // STEP)
        count = -(-steps // _PIECE)
        known = np.concatenate([before, samples, np.zeros(count * _PIECE * STEP - len(samples), np.float32)])
        length = (_LEAD + _PIECE) * STEP + _BEFORE
        pieces = np.lib.stride_tricks.sliding_window_view(known, length)[:: _PIECE * STEP]
        views = np.lib.stride_tricks.sliding_window_view(pieces, STEP + _BEFORE, axis=1)[:, ::STEP]
        heard.append(listener.hear(views)[:, _LEAD:].reshape(-1)[:steps])
        before = known[len(samples) :][: len(before)] if len(samples) >= len(before) else before
    return np.concatenate(heard) if heard else np.zeros(0, np.float32)


def main() -> None:
    video, track, containers, target = sys.argv[1:]
    command = ["ffmpeg", "-v", "error", "-nostdin", "-format_whitelist", containers, "-i", video]
    # async fills gaps in the timestamps, without which everything after them would seem early.
    command += ["-map", f"0:a:{track}", "-ac", "1", "-af", "aresample=async=1", "-ar", str(SAMPLES)]
    with subprocess.Popen([*command, "-f", "s16le", "-"], stdout=subprocess.PIPE) as ffmpeg:
        if (sound := ffmpeg.stdout) is not None:
            size = _TOGETHER * _PIECE * STEP * 2
            np.save(target, listen(iter(lambda: sound.read(size), b"")))
    if ffmpeg.returncode:
        raise SystemExit("FFmpeg gave only a part of the sound")


if __name__ == "__main__":
    main()
