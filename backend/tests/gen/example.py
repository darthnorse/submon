"""An example of everything the web pages show: files that FFmpeg made, with made-up titles."""

import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from fake_media_server import FakeEpisode, FakeLibrary, FakeTitle
from gen.library import MediaSpec, die_hard, make_library
from gen.media import AudioSpec, SubSpec
from gen.subtitles import BILINGUAL_LAYOUTS, Cue, make_cues, make_pgs, to_srt, with_texts

INJECTION = '<img src=x onerror="document.title=1">'
FILMS = 36
"""More than one page of them."""
LINES = 120
"""Of each subtitle. SubMon confirms no timing with fewer than 100."""
_SECONDS = 560


@dataclass
class Example:
    libraries: list[FakeLibrary]
    images: dict[str, bytes] = field(default_factory=dict)
    """As Plex and as the other two address them."""


@dataclass(frozen=True)
class Picture:
    poster: bytes
    background: bytes


PICTURE_SIZES = ("300x450", "1280x720")


def images_of(titles: list[FakeTitle], looks: dict[str, Picture]) -> dict[str, bytes]:
    """The pictures of each title whose `poster` names a look."""
    images = {}
    for title in titles:
        if look := title.poster:
            for name, kind, picture in (
                ("Primary", "thumb", looks[look].poster),
                ("Backdrop", "art", looks[look].background),
            ):
                images[f"{title.id}/{name}/{look}"] = picture
                images[f"/library/metadata/{title.id}/{kind}/{look}"] = picture
    return images


def make_example(folder: Path) -> None:
    """Below `folder`, `films` and `tv`. Takes FFmpeg a few seconds, so make it once and copy it."""
    films, shows = folder / "films", folder / "tv"
    die_hard(films)
    english, spanish = _srt("en"), _srt("es")
    plain = [SubSpec(english, "srt", "eng")]
    clips = {
        "one.mkv": MediaSpec(_SECONDS, [AudioSpec("eng")], plain),
        "two.mkv": MediaSpec(
            _SECONDS, [AudioSpec("eng")], [*plain, SubSpec(spanish, "srt", "spa", title="Latino")]
        ),
        "silent.mkv": MediaSpec(_SECONDS, [AudioSpec("swe")]),
        "many.mkv": MediaSpec(
            _SECONDS,
            [AudioSpec("eng", default=True), AudioSpec("eng", title="Commentary"), AudioSpec("fre")],
            [
                *(SubSpec(english, "srt", "eng", title="SDH", hearing_impaired=True), *plain),
                SubSpec(make_pgs(), "sup", "spa", title="Spanish (Spain)"),
                *(SubSpec(_srt("sv"), "srt", "swe", forced=True), SubSpec(english, "srt", None)),
            ],
        ),
    }
    made = make_library(folder / "clips", clips)
    one, two, silent, many = (made / name for name in clips)
    for n in range(FILMS):
        name = _film(n)
        _put([one, two, silent][n % 3], films / f"{name}.mkv")
        for language in ("sv", "en", "es")[: n % 4]:
            _write(films / f"{name}.{language}.srt", _srt(language))
    for name in ("Amélie (2001)/Amélie (2001)", "Markup (2010)/Markup (2010)", "White (1994)/White (1994)"):
        _put(two, films / f"{name}.mkv")
    _put(many, films / "Black (1970)/Black (1970).mkv")
    _write(films / "Black (1970)/Black (1970).srt", _mixed())
    _put(silent, films / "Bashir (2008)/Bashir (2008).mkv")
    _write(films / "Bashir (2008)/Bashir (2008).sv.srt", _srt("sv"))
    versions = films / "Versions (1982)"
    _put(many, versions / "Versions (1982) Final cut.mkv")
    _put(one, versions / "Versions (1982) Theatrical.mkv")
    _write(versions / "Versions (1982) Theatrical.sv.srt", _srt("sv"))
    _write(films / "Broken (1999)/Broken (1999).mkv", "This is not a video.")
    whole = two.read_bytes()
    partial = films / "Partial (1998)/Partial (1998).mkv"
    partial.parent.mkdir()
    # Within the first picture: FFprobe does not read as far as a later end.
    partial.write_bytes(whole[: whole.index(b"\x1f\x43\xb6\x75") + 100])
    review = films / "Review (2020)/Review (2020)"
    _put(one, Path(f"{review}.mkv"))
    # The name says Swedish.
    _write(Path(f"{review}.sv.srt"), english)
    _write(Path(f"{review}.srt"), spanish)
    _write(review.parent / "Something else.sv.srt", _srt("sv"))
    _put(one, films / "Holiday/Not on the server.mkv")

    for _, _, _, name, beside in _episodes():
        _put(silent if beside == "none" else one, shows / f"{name}.mkv")
        if beside in ("sv", "en"):
            _write(shows / f"{name}.sv.srt", _srt(beside))
        if beside == "mixed":
            _write(shows / f"{name}.srt", _mixed())
    _put(one, shows / "Łódź/Behind the scenes.mkv")


def example() -> Example:
    """What the media server says of these files, with one file that it lists and that is not there."""
    films = [
        FakeTitle(
            "f0", "Die Hard", 1988, {"imdb": "tt0095016", "tmdb": "562"}, files=_file("Die Hard (1988)")
        ),
        _pictured("f1", "Amélie", 2001, "hills", _file("Amélie (2001)")),
        FakeTitle("f2", INJECTION, 2010, summary=INJECTION, files=_file("Markup (2010)")),
        _pictured("f3", "White", 1994, "white", _file("White (1994)")),
        _pictured("f4", "Black", 1970, "black", _file("Black (1970)")),
        FakeTitle("f5", "ואלס עם באשיר", 2008, files=_file("Bashir (2008)")),
        FakeTitle(
            *("f6", "Versions", 1982),
            files=(
                "/data/films/Versions (1982)/Versions (1982) Final cut.mkv",
                "/data/films/Versions (1982)/Versions (1982) Theatrical.mkv",
            ),
        ),
        FakeTitle("f7", "Broken", 1999, files=_file("Broken (1999)")),
        FakeTitle("f8", "Partial", 1998, files=_file("Partial (1998)")),
        FakeTitle("f9", "Review", 2020, files=_file("Review (2020)")),
        *(
            FakeTitle(
                f"g{n}",
                f"{_NAMES[n % 12]} {_ENDS[n // 12]}",
                1980 + n,
                files=(f"/data/films/{_film(n)}.mkv",),
            )
            for n in range(FILMS)
        ),
    ]
    episodes = [
        FakeEpisode(f"e{n}", season, number, names, (f"/data/shows/{file}.mkv",))
        for n, (season, number, names, file, _) in enumerate(_episodes())
    ]
    episodes.append(FakeEpisode("e99", None, None, ("",), ("/data/shows/Łódź/Behind the scenes.mkv",)))
    show = _pictured("s1", "Łódź", 2015, "white", ())
    show.episodes = episodes
    looks = {
        look: Picture(*(make_picture(EVENING if look == "hills" else look, size) for size in PICTURE_SIZES))
        for look in {title.poster for title in (*films, show) if title.poster}
    }
    return Example(
        [
            FakeLibrary("1", "Films", "movie", ("/data/films",), films),
            FakeLibrary("2", "סדרות", "series", ("/data/shows",), [show]),
        ],
        images_of([*films, show], looks),
    )


_NAMES = (
    *("Winter Light", "The Last Ferry", "Paper Boats", "A Room in Lund", "Salt", "The Long Way Down"),
    *("Harbour", "Two Brothers", "The Orchard", "Nine Days", "Glass", "Northbound"),
)
_ENDS = ("", "Returns", "Revisited")


def _film(n: int) -> str:
    name = f"{_NAMES[n % 12]} {_ENDS[n // 12]}".strip()
    return f"{name} ({1980 + n})/{name} ({1980 + n})"


def _file(name: str) -> tuple[str]:
    return (f"/data/films/{name}/{name}.mkv",)


def _pictured(id: str, name: str, year: int, color: str, files: tuple[str, ...]) -> FakeTitle:
    summary = " ".join(
        [f"A story of {color} that is long enough to need more than one line on the page."] * 4
    )
    ids = {"tmdb": f"{year}"}
    return FakeTitle(id, name, year, ids, summary, poster=color, background=color, files=files)


def _episodes() -> list[tuple[int, int, tuple[str, ...], str, str]]:
    """Season, number, names, the file without its ending, and what is beside it."""
    found: list[tuple[int, int, tuple[str, ...], str, str]] = [
        (season, number, (f"Part {number}",), f"Łódź/Season {season}/Łódź S{season:02}E{number:02}", "sv")
        for season, numbers in ((0, 2), (1, 4), (2, 4))
        for number in range(1, numbers + 1)
    ]
    third = "Łódź/Season 3/Łódź S03"
    return [
        *found,
        (3, 1, ("The beginning",), f"{third}E01", "none"),
        (3, 2, ("Two in one", "The other half"), f"{third}E02-E03", "sv"),
        (3, 4, ("",), f"{third}E04", "mixed"),
        (3, 5, ("The end",), f"{third}E05", ""),
    ]


def lines_of_example(file_name: str) -> list[Cue]:
    """The English text inside the videos that have one."""
    return make_cues("en", count=LINES, seed=1)


def _srt(language: str) -> str:
    return to_srt(make_cues(language, count=LINES, seed=1))


def _mixed() -> str:
    first, second = ([cue.text for cue in make_cues(each, count=LINES, seed=2)] for each in ("en", "sv"))
    return to_srt(with_texts(BILINGUAL_LAYOUTS["alternating"](first, second)))


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _put(clip: Path, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(clip, path)


_HILLS = ("0.42+0.06*sin(9*X/W)+0.02*sin(41*X/W)", "0.60+0.05*sin(6*X/W+2)+0.015*sin(57*X/W)")
"""How far down each row of hills begins."""


@dataclass(frozen=True)
class Scene:
    """The colors of a picture, each as red, green and blue."""

    sky: tuple[str, str, str]
    sun: tuple[int, int, int]
    far: tuple[int, int, int]
    near: tuple[int, int, int]
    town: tuple[int, int, int]
    light: tuple[int, int, int]
    turned: float = 0
    """Moves the hills and the town."""


EVENING = Scene(
    sky=("90+190*Y/H", "70+110*Y/H", "120+10*Y/H"),
    sun=(255, 236, 190),
    far=(120, 84, 110),
    near=(52, 44, 70),
    town=(16, 18, 30),
    light=(255, 214, 130),
)


def _hills(scene: Scene) -> str:
    """A low sun, hills, and a town with lights: bright, dark and full of edges."""
    far, near = (f"gt(Y/H,{top.replace('X/W', f'(X/W+{scene.turned})')})" for top in _HILLS)
    town = f"gt(Y/H,0.80-0.10*abs(sin(floor(X/W*34+{scene.turned}*50)*7)))"
    light = "lt(mod(X,W/136),W/300)*lt(mod(Y,H/60),H/130)*gt(sin(floor(X/W*136)*3+floor(Y/H*60)*5),0.2)"
    sun = f"lt(hypot(X/W-0.7+{scene.turned}/3,(Y/H-0.36)*H/W),0.05)"
    layers = zip("rgb", scene.sky, scene.sun, scene.far, scene.near, scene.town, scene.light, strict=True)
    channels = (
        f"{name}='if({town},if({light},{lit},{dark}),if({near},{hill},if({far},{haze},if({sun},{disc},{sky}))))'"
        for name, sky, disc, haze, hill, dark, lit in layers
    )
    return "geq=" + ":".join(channels)


def make_picture(look: str | Scene, size: str) -> bytes:
    if isinstance(look, Scene):
        source = f"color=size={size},format=gbrp,{_hills(look)}"
    else:
        source = f"color=color={look}:size={size}"
    command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source]
    command += ["-frames:v", "1", "-f", "mjpeg", "-"]
    return subprocess.run(command, check=True, capture_output=True, timeout=60).stdout
