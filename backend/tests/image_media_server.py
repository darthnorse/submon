"""The media server for `check_image.py`, in a container beside SubMon. It ends with its container."""

import threading

from fake_media_server import FakeLibrary, FakeMediaServer, FakeTitle, serving

FILE = "/data/films/Die Hard (1988)/Die Hard (1988).mkv"
FILMS = FakeLibrary(
    "1", "Films", "movie", ("/data/films",), [FakeTitle("7", "Die Hard", 1988, files=(FILE,))]
)
PORT = 8096

if __name__ == "__main__":
    with serving(FakeMediaServer("jellyfin", [FILMS]), at=("0.0.0.0", PORT)):  # noqa: S104
        threading.Event().wait()
