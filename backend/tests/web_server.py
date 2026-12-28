"""The real SubMon for `frontend/e2e`, with fake media servers, a fake plex.tv and generated files.

Started with its options as JSON. It prints its addresses as one line of JSON when it is ready, does what the
lines on its standard input name, and ends when that is closed.
"""

import json
import shutil
import socket
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

import uvicorn
from sqlalchemy.orm import Session

from fake_media_server import (
    TOKEN,
    FakeEpisode,
    FakeLibrary,
    FakeMediaServer,
    FakeSubtitle,
    FakeTitle,
    FakeUser,
    Reply,
    serving,
)
from fake_plex_tv import FakePlexTv, connection, resource
from fake_subtitle_site import ALLOWANCE, FakeSubtitleSite
from gen.example import Example, example, lines_of_example, make_example
from gen.household import MOVIES, SERIES, household, lines_of_household, make_household
from gen.library import die_hard, make_library
from gen.past import write_many_events, write_many_titles, write_past
from gen.subtitles import to_srt, translate_cues
from submon.api.app import create_app
from submon.api.errors import ApiError
from submon.api.service import Service
from submon.config import Config
from submon.downloads.permission import LibraryFiles
from submon.worker.schedule import change_settings

OFF = {path: Reply(502) for path in ("/System/Info/Public", "/System/Info", "/Library/VirtualFolders")}
SPANISH_FILM = "/data/films/Winter Light (1980)/Winter Light (1980).mkv"
USER, USER_PASSWORD = "pat-example", "r1ght password"


@dataclass(frozen=True)
class Options:
    folder: str
    web: str
    films: int = 60
    mounted: bool = True
    """Without it, SubMon sees none of the folders."""
    plex_expires_in: int = 900
    plex_listed: bool = True
    """Without it, Plex lists the server only with an address where nobody answers."""
    example: str | None = None
    """The folder with the files of `gen.example`, which are made when it is not there. Then `films` and
    `mounted` mean nothing."""
    is_household: bool = False
    """`example` is for the files of `gen.household` instead."""
    has_app_key: bool = True
    """Without it, SubMon cannot use OpenSubtitles.com."""
    mounted_at: str | None = None
    """Where SubMon sees `folder/media`, when that was mounted somewhere for it."""


@dataclass(frozen=True)
class Addresses:
    submon: str
    media: str
    """The folder that the libraries are mounted below, as SubMon sees it."""
    files: str
    """The same as the tests see it."""
    plex: str
    jellyfin: str
    emby: str
    token: str = TOKEN
    user: str = USER
    password: str = USER_PASSWORD


def libraries(options: Options, media: Path) -> list[FakeLibrary]:
    films = [f"Film {n} (2001)/Film {n} (2001).mkv" for n in range(options.films)]
    lost = [f"Gone {n} (1999)/Gone {n} (1999).mkv" for n in range(options.films // 20)]
    episodes = [f"Łódź/Season 1/Łódź S01E{n:02}.mkv" for n in range(1, 13)]
    if options.mounted:
        die_hard(media / "films")
        make_library(media / "films", {name: name.encode() for name in films})
        make_library(media / "tv", {name: name.encode() for name in episodes})
    else:
        media.mkdir(exist_ok=True)
    listed = ["Die Hard (1988)/Die Hard (1988).mkv", *films, *lost]
    movies = [
        FakeTitle(f"f{n}", Path(name).stem, files=(f"/data/films/{name}",)) for n, name in enumerate(listed)
    ]
    shown = [
        FakeEpisode(f"e{n}", 1, n, (f"Episode {n}",), (f"/data/shows/{name}",))
        for n, name in enumerate(episodes, 1)
    ]
    anime = [FakeTitle(f"a{n}", f"Anime {n}", files=(f"/data/anime/{n}.mkv",)) for n in range(12)]
    return [
        FakeLibrary("1", "Films", "movie", ("/data/films",), movies),
        FakeLibrary("2", "סדרות", "series", ("/data/shows",), [FakeTitle("s1", "Łódź", episodes=shown)]),
        FakeLibrary("3", "Anime", "movie", ("/data/anime",), anime),
        FakeLibrary("4", "Home videos", "movie", ("/data/home",)),
        FakeLibrary("5", "Everything", "mixed", ("/data/everything",)),
        FakeLibrary("6", "Music", "artist", ("/data/music",)),
    ]


def copy_example(folder: Path, media: Path, *, is_household: bool) -> Example:
    if not folder.exists():
        unfinished = folder.with_name(f"{folder.name}-unfinished")
        (make_household if is_household else make_example)(unfinished)
        unfinished.rename(folder)
    for name in (MOVIES, SERIES) if is_household else ("films", "tv"):
        shutil.copytree(folder / name, media / name, dirs_exist_ok=True)
    return household(folder) if is_household else example()


def is_ready(service: Service) -> bool:
    try:
        service.check_ready()
    except ApiError as error:
        if not error.retryable:
            raise
        return False
    return True


def main() -> None:
    options = Options(**json.loads(sys.argv[1]))
    folder = Path(options.folder)
    media = folder / "media"
    made = (
        copy_example(Path(options.example), media, is_household=options.is_household)
        if options.example
        else Example(libraries(options, media))
    )
    seen = Path(options.mounted_at) if options.mounted_at else media
    found = made.libraries
    users = {USER: FakeUser(USER_PASSWORD)}
    with (
        serving(FakeMediaServer("plex", found, images=made.images)) as plex,
        serving(FakeMediaServer("jellyfin", found, images=made.images, users=users)) as jellyfin,
        serving(FakeMediaServer("emby", found, images=made.images, users=users)) as emby,
        serving(FakePlexTv(expires_in=options.plex_expires_in)) as plex_tv,
    ):
        own = plex.address if options.plex_listed else "http://127.0.0.1:1"
        plex_tv.resources = [
            resource(connection("http://127.0.0.1:1"), id="server-9", name="Server of a friend", owned=False),
            resource(connection(own)),
        ]
        config = Config(
            folder=folder / "config",
            port=0,
            web=Path(options.web),
            media=seen,
            opensubtitles_key="key" if options.has_app_key else None,
        )
        site = FakeSubtitleSite(lines_of_household if options.is_household else lines_of_example, slow=3)
        files = LibraryFiles(config.journals)
        app = create_app(config, files=files, plex=plex_tv.hosts, connect=site.connect)
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
            settings = uvicorn.Config(app, ws="none", log_level="warning", access_log=False)
            server = uvicorn.Server(settings)
            addresses = Addresses(
                f"http://127.0.0.1:{port}",
                str(seen),
                str(media),
                plex.address,
                jellyfin.address,
                emby.address,
            )

            def follow() -> None:
                service: Service = app.state.service
                while not is_ready(service):
                    time.sleep(0.02)
                with service.sessions.begin() as db:
                    # The machine that tests may be small.
                    change_settings(db, {"probe_workers": 1, "language_workers": 1})

                def store(write: Callable[[Session], None]) -> None:
                    with service.sessions.begin() as db:
                        write(db)

                print(json.dumps(asdict(addresses)), flush=True)
                kept = FakeSubtitle(
                    77, to_srt(translate_cues(lines_of_example(SPANISH_FILM), "es", seed=2)).encode(), "es"
                )
                does: dict[str, Callable[[], None]] = {
                    "allow at Plex": plex_tv.allow,
                    "end the sign-ins at Jellyfin": jellyfin.issued.clear,
                    "switch Jellyfin off": lambda: jellyfin.replies.update(OFF),
                    "write thirty days": lambda: store(write_past),
                    "write many events": lambda: store(write_many_events),
                    "write many titles": lambda: store(write_many_titles),
                    "keep a subtitle in Jellyfin": lambda: jellyfin.subtitles.update({SPANISH_FILM: [kept]}),
                    "leave two downloads": lambda: setattr(site, "used", ALLOWANCE - 2),
                    "make the first library anew": lambda: setattr(found[0], "id", "7"),
                }
                for line in sys.stdin:
                    does[line.strip()]()
                    print("{}", flush=True)
                server.should_exit = True

            threading.Thread(target=follow, daemon=True).start()
            server.run(sockets=[listener])


if __name__ == "__main__":
    main()
