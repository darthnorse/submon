"""A library as in a home: invented titles from ten decades, with gaps as they come about over the years."""

import shutil
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path, PurePath
from random import Random

from fake_media_server import FakeEpisode, FakeLibrary, FakeTitle
from gen.example import EVENING, PICTURE_SIZES, Example, Picture, Scene, images_of, make_picture
from gen.media import AudioSpec, SubSpec, make_media
from gen.subtitles import BILINGUAL_LAYOUTS, Cue, make_cues, to_srt, with_texts

MOVIES, SERIES = "movies", "series"
"""The folders. The media server has them below `/data`."""

_TAGS = {"en": "eng", "es": "spa", "sv": "swe"}
_SECONDS_PER_LINE = 4.6


@dataclass(frozen=True)
class _Video:
    """One file, without its ending."""

    path: str
    minutes: int
    audio: str
    inside: tuple[str, ...]
    beside: tuple[str, ...]
    """`es` is a subtitle with that language in its name. `?` has none in it and two in its text."""


@dataclass(frozen=True)
class _Show:
    name: str
    year: int
    seasons: tuple[int, ...]
    minutes: int
    inside: tuple[str, ...] = ("en",)
    beside: dict[str, tuple[float, float]] = field(default_factory=dict)
    """How many of 1 have it, in the first season and in the last one."""
    audio: str = "en"
    specials: int = 0
    unknown: float = 0
    folder: str = ""


_BOTH = {"es": (1.0, 1.0), "sv": (1.0, 1.0)}
_SHOWS = (
    _Show("The Ninth Ferry", 2016, (8, 8, 8, 10), 52, beside={"es": (1.0, 0.5), "sv": (1.0, 0.9)}),
    _Show("Nordviken", 2012, (10, 10, 10), 58, ("sv",), {"en": (1.0, 1.0), "es": (0.6, 0.1)}, "sv"),
    _Show("Umbra Station", 2021, (10, 10, 6), 49, ("en", "es"), {"sv": (0.9, 0.0)}, specials=2),
    _Show("Glasshouse Lane", 2004, (24, 24, 24, 22, 22, 24), 43, beside={"es": (0.2, 0.9), "sv": (0.0, 0.8)}),
    _Show("Casa Almendro", 2018, (12, 12), 47, ("es",), {"en": (1.0, 0.9), "sv": (0.7, 0.5)}, "es"),
    _Show("Low Tide Detectives", 2019, (6, 6, 6), 56, ("en", "es", "sv")),
    _Show("The Understudy Club", 2009, (22, 22, 20, 13), 22, beside={"es": (0.95, 0.6), "sv": (0.5, 0.3)}),
    _Show("Small Hours Bakery", 2023, (8,), 31, (), {"en": (1.0, 1.0), "es": (0.5, 0.5), "sv": (0.9, 0.9)}),
    _Show("Kilnwood", 1998, (13, 13, 13), 44, (), {"en": (0.9, 1.0), "es": (0.1, 0.5), "sv": (0.6, 0.7)}),
    _Show("Moss and Fern", 2017, (26, 26), 11, ("sv",), {"en": (0.4, 0.9)}, "sv", folder="Kids/"),
    _Show("Captain Pepperpot", 1984, (13, 13), 24, (), {"sv": (1.0, 0.8), "en": (0.3, 0.3)}, folder="Kids/"),
    _Show("Quiet Kilometres", 2020, (6, 6), 63, beside=_BOTH, specials=3),
    _Show("Sector Nine Radio", 1976, (12, 14, 14), 51, (), {"en": (0.8, 0.9), "es": (0.0, 0.2)}, unknown=0.1),
    _Show("Bröderna Falk", 1989, (6, 6), 58, ("sv",), {"en": (0.5, 0.0)}, "sv"),
    _Show("The Cartographer's Year", 2014, (8, 8), 54, beside={"es": (1.0, 0.8), "sv": (1.0, 1.0)}),
    _Show("Los Vecinos del Quinto", 2007, (16, 16, 14), 50, (), {"es": (0.9, 0.9), "en": (0.2, 0.4)}, "es"),
    _Show("Marginal Notes", 2022, (10, 10), 38, ("en", "es", "sv")),
    _Show(
        "Tidewater County", 2001, (22, 22, 22), 42, beside={"es": (0.4, 0.8), "sv": (0.2, 0.3)}, unknown=0.04
    ),
    _Show("Planet Allotment", 2011, (6, 6, 6, 6), 29, beside={"sv": (0.7, 1.0), "es": (0.0, 0.5)}),
    _Show("The Long Apprenticeship", 2024, (8,), 55, beside={"sv": (0.4, 0.4), "es": (0.25, 0.25)}),
    _Show("Saltmarsh", 2015, (8, 8, 8), 57, beside=_BOTH),
)

_MADE_IN = {
    **{1930: 2, 1940: 4, 1950: 7, 1960: 9, 1970: 12},
    **{1980: 19, 1990: 24, 2000: 22, 2010: 25, 2020: 16},
}
"""How many movies of each decade."""
_FIRST = ("Quiet", "Borrowed", "Painted", "Paper", "Winter", "Hollow", "Distant", "Silver", "Crooked")
_SECOND = (
    *("Orchard", "Harbour", "Lantern", "Telegram", "Viaduct", "Season", "Garden", "Staircase", "Island"),
    *("Orchestra", "Alibi", "Summer"),
)
_OTHER = (
    *("A Room in Lund", "Nine Days of Rain", "Salt on the Window", "Northbound Local", "Before the Ferry"),
    *("Two Brothers and a Boat", "The Man Who Sold Ladders", "Half Past Yesterday", "Letters from Kiruna"),
    *(
        "What the Gardener Saw",
        "Goodnight, Platform Four",
        "The Weight of Small Things",
        "Ask the Lighthouse",
    ),
    *("Our Neighbour the Admiral", "Eleven Umbrellas", "The Bee Inspector", "No Tram on Sunday"),
    *("Everything but the Piano", "The Clockmaker's Holiday", "Snow in the Suitcase"),
)
_SWEDISH = ("Den sista sommarstugan", "Brevet till Ystad", "Tre dagar i mars", "Fyrvaktarens syster")
_SPANISH = ("La casa de los relojes", "Un verano sin mapas", "El tren de las seis", "Las cartas de Inés")
_KIDS = ("Otto Builds a Raft", "The Hedgehog Post", "Pim and the Moon Bus", "The Very Late Dragon")

_EPISODES = (
    *("The Key Under the Stone", "Low Water", "A Visitor", "What the Neighbours Heard", "The Second Letter"),
    *("Inventory", "Fog Warning", "Old Friends", "The Wrong Coat", "Half a Map", "Closing Time", "The Guest"),
    *("Loose Ends", "A Long Way Round", "The Quiet Half", "Paper Trail", "Night Shift", "Snowed In"),
    *("The Lighthouse Question", "Bad Reception", "Two Truths", "Borrowed Time", "The Birthday", "Ashore"),
)
_PLACES = (
    "a small harbour town",
    "a village at the end of the railway",
    "a tenement by the canal",
    "an island",
)
_WHO = ("A retired surveyor", "Two sisters", "A young doctor", "A night porter", "The new schoolteacher")
_WHAT = (
    *("finds a letter that was posted thirty years ago", "takes over a shop that nobody remembers opening"),
    *("agrees to look after a house for one winter", "is asked to settle an old quarrel"),
)

_SCENES = {
    "evening": EVENING,
    "noon": Scene(
        ("120+90*Y/H", "170+60*Y/H", "225"),
        *((255, 250, 225), (136, 164, 178), (74, 112, 84), (44, 58, 52), (236, 228, 196)),
        turned=0.3,
    ),
    "winter": Scene(
        ("176+50*Y/H", "196+34*Y/H", "212+20*Y/H"),
        *((250, 246, 236), (196, 208, 218), (150, 166, 182), (62, 74, 92), (255, 222, 150)),
        turned=0.55,
    ),
    "night": Scene(
        ("10+24*Y/H", "16+34*Y/H", "38+52*Y/H"),
        *((236, 236, 220), (26, 40, 66), (14, 24, 42), (6, 10, 18), (255, 206, 120)),
        turned=0.8,
    ),
    "autumn": Scene(
        ("226-30*Y/H", "186-20*Y/H", "140"),
        *((255, 240, 200), (178, 120, 72), (122, 66, 38), (52, 34, 28), (255, 220, 150)),
        turned=1.1,
    ),
    "sea": Scene(
        ("96+70*Y/H", "150+50*Y/H", "160+36*Y/H"),
        *((250, 244, 210), (60, 124, 132), (24, 82, 94), (14, 40, 50), (240, 220, 160)),
        turned=1.4,
    ),
}


def make_household(folder: Path) -> None:
    """Below `folder`: `movies`, `series` and `pictures`. Takes a minute, so make it once."""
    clips = _Clips(folder / "clips")
    for kind, videos in ((MOVIES, _movie_files()), (SERIES, _episode_files())):
        for video in videos:
            clips.put(video, folder / kind)
    _add_what_needs_a_look(folder / MOVIES)
    (folder / "pictures").mkdir()
    for name, scene in _SCENES.items():
        for size in PICTURE_SIZES:
            (folder / "pictures" / f"{name}-{size}.jpg").write_bytes(make_picture(scene, size))


def household(folder: Path) -> Example:
    """What the media server says of the files that `make_household` made there."""
    looks = {
        name: Picture(*((folder / "pictures" / f"{name}-{size}.jpg").read_bytes() for size in PICTURE_SIZES))
        for name in _SCENES
    }
    movies = [
        FakeTitle(
            *(f"m{n}", name, year),
            **_pictured(name),
            files=tuple(f"/data/{MOVIES}/{path}.mkv" for path in _versions(name, year)),
        )
        for n, (name, year) in enumerate(_movies())
    ]
    shows = [
        FakeTitle(
            *(f"s{n}", show.name, show.year),
            **_pictured(show.name),
            episodes=[
                FakeEpisode(
                    *(f"s{n}e{season}x{number}", season, number),
                    (_EPISODES[(season * 7 + number) % len(_EPISODES)],),
                    (f"/data/{SERIES}/{_episode_path(show, season, number)}.mkv",),
                )
                for season, number in _episodes(show)
            ],
        )
        for n, show in enumerate(_SHOWS)
    ]
    return Example(
        [
            FakeLibrary("1", "Movies", "movie", (f"/data/{MOVIES}",), movies),
            FakeLibrary("2", "Series", "series", (f"/data/{SERIES}",), shows),
        ],
        images_of([*movies, *shows], looks),
    )


def _pictured(name: str) -> dict[str, str]:
    chance = Random(name)
    look = chance.choice(list(_SCENES))
    summary = (
        f"{chance.choice(_WHO)} in {chance.choice(_PLACES)} {chance.choice(_WHAT)}. "
        "By the time the first snow falls, nobody there is quite who they said they were."
    )
    return {
        "summary": summary.replace("Two sisters", "The younger of two sisters"),
        "poster": look,
        "background": look,
    }


def _movies() -> Iterator[tuple[str, int]]:
    """Name and year, always the same."""
    chance = Random("movies")
    names = [f"The {first} {second}" for first in _FIRST for second in _SECOND]
    names += [*_OTHER, *_SWEDISH, *_SPANISH, *_KIDS]
    chance.shuffle(names)
    for decade, number in _MADE_IN.items():
        for _ in range(number):
            name = names.pop()
            yield name, decade + chance.randrange(10 if decade < 2020 else 7)


def _movie_path(name: str, year: int) -> str:
    title = f"{name} ({year})"
    return f"{'Kids/' if name in _KIDS else ''}{title}/{title}"


def _versions(name: str, year: int) -> list[str]:
    path = _movie_path(name, year)
    return [f"{path} - Restored", f"{path} - Theatrical"] if year in (1955, 1983) else [path]


def _movie_files() -> Iterator[_Video]:
    for name, year in _movies():
        chance = Random(f"{name} {year}")
        audio = "sv" if name in _SWEDISH else "es" if name in _SPANISH else "en"
        newer = (year - 1930) / 100
        inside = (audio,) if chance.random() < 0.35 + newer / 2 else ()
        if inside and chance.random() < newer / 3:
            inside = ("en", "es", "sv")
        likely = {"en": 0.8, "sv": 0.45 + newer / 2, "es": 0.15 + newer / 1.6}
        beside = [code for code, part in likely.items() if code not in inside and chance.random() < part]
        if chance.random() < 0.02:
            beside.append("?")
        for path in _versions(name, year):
            yield _Video(path, chance.choice((84, 97, 112, 128)), audio, inside, tuple(beside))


def _episodes(show: _Show) -> Iterator[tuple[int, int]]:
    for season, number in enumerate((show.specials, *show.seasons)):
        for episode in range(1, number + 1):
            yield season, episode


def _episode_path(show: _Show, season: int, number: int) -> str:
    title = f"{show.name} ({show.year})"
    folder = "Specials" if season == 0 else f"Season {season:02}"
    return f"{show.folder}{title}/{folder}/{show.name} - S{season:02}E{number:02}"


def _episode_files() -> Iterator[_Video]:
    for show in _SHOWS:
        chance = Random(show.name)
        for season, number in _episodes(show):
            later = max(season - 1, 0) / max(len(show.seasons) - 1, 1)
            beside = [
                code
                for code, (first, last) in show.beside.items()
                if chance.random() < first + (last - first) * later
            ]
            if chance.random() < show.unknown:
                beside.append("?")
            path = _episode_path(show, season, number)
            yield _Video(path, show.minutes, show.audio, show.inside, tuple(beside))


def _add_what_needs_a_look(movies: Path) -> None:
    folders = sorted(folder for folder in movies.iterdir() if folder.name != "Kids")
    first, second, third, fourth = folders[3], folders[40], folders[77], folders[101]
    # The name says Swedish.
    (first / f"{first.name}.sv.srt").write_text(_lines("en", 84), encoding="utf-8")
    (second / f"{second.name}.srt").write_text(_lines("es", 84), encoding="utf-8")
    (third / "Subtitles from the old disc.sv.srt").write_text(_lines("sv", 84), encoding="utf-8")
    [video] = fourth.glob("*.mkv")
    video.write_text("The copy ended here.", encoding="utf-8")
    holiday = movies / "Holiday 2019"
    holiday.mkdir()
    shutil.copyfile(next(first.glob("*.mkv")), holiday / "Beach.mkv")


def lines_of_household(file_name: str) -> list[Cue]:
    """The text inside the video, in English, where it has one."""
    return _cues("en", _minutes()[file_name])


@cache
def _minutes() -> dict[str, int]:
    return {
        f"{PurePath(video.path).name}.mkv": video.minutes for video in (*_movie_files(), *_episode_files())
    }


def _cues(language: str, minutes: int) -> list[Cue]:
    cues = make_cues(language, count=round(minutes * 60 / _SECONDS_PER_LINE), seed=minutes)
    return [cue for cue in cues if cue.end < minutes * 60 - 20]


def _lines(language: str, minutes: int) -> str:
    return to_srt(_cues(language, minutes))


def _two_languages() -> str:
    first, second = ([cue.text for cue in make_cues(code, count=60, seed=2)] for code in ("en", "sv"))
    return to_srt(with_texts(BILINGUAL_LAYOUTS["alternating"](first, second)))


class _Clips:
    """Files of the same length and with the same tracks are copies of one."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True)
        self._folder = folder
        # For a moment only: the picture makes the video as long as it says, and a whole sound would be large.
        self._sound = make_media(folder / "sound.mkv", duration=1, audio=[AudioSpec(None)], subtitles=[])

    def put(self, video: _Video, below: Path) -> None:
        path = below / f"{video.path}.mkv"
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self._clip(video), path)
        for code in video.beside:
            name, text = (
                ("srt", _two_languages()) if code == "?" else (f"{code}.srt", _lines(code, video.minutes))
            )
            Path(f"{below / video.path}.{name}").write_text(text, encoding="utf-8")

    def _clip(self, video: _Video) -> Path:
        path = self._folder / f"{'-'.join((str(video.minutes), video.audio, *video.inside))}.mkv"
        if not path.exists():
            inside = [SubSpec(_lines(code, video.minutes), "srt", _TAGS[code]) for code in video.inside]
            sound = AudioSpec(_TAGS[video.audio], default=True, source=self._sound)
            make_media(path, duration=video.minutes * 60, audio=[sound], subtitles=inside)
        return path
