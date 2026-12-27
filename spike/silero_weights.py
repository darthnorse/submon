"""Usage: uv run --no-project --with onnx silero_weights.py silero_vad_16k_sequence.onnx TARGET.npz

Takes the numbers out of the ONNX file that the silero-vad package on PyPI contains, so that numpy can run it.
"""

import hashlib
import sys
from pathlib import Path

import numpy as np
import onnx
from onnx import numpy_helper

NAMES = {
    "stft.forward_basis_buffer": "waves",
    **{f"encoder.{n}.{part}": f"{part}{n}" for n in range(4) for part in ("weight", "bias")},
    "onnx::LSTM_209": "lstm_input",
    "onnx::LSTM_210": "lstm_memory",
    "onnx::LSTM_211": "lstm_bias",
    "output.weight": "last_weight",
    "output.bias": "last_bias",
}


def main() -> None:
    source, target = map(Path, sys.argv[1:])
    print("sha256", hashlib.sha256(source.read_bytes()).hexdigest())
    found = {
        NAMES[tensor.name]: numpy_helper.to_array(tensor).squeeze()
        for tensor in onnx.load(source).graph.initializer
    }
    # ONNX keeps one bias for the input and one for the memory, which are only ever used as their sum.
    found["lstm_bias"] = found["lstm_bias"].reshape(2, -1).sum(axis=0)
    np.savez_compressed(target, **found)


if __name__ == "__main__":
    main()
