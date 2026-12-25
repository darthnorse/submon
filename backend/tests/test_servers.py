import logging
import traceback
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from fake_media_server import (
    JPEG,
    PAGE,
    SERVER_ID,
    TOKEN,
    Asked,
    FakeEpisode,
    FakeLibrary,
    FakeMediaServer,
    FakeTitle,
    Reply,
    serving,
)
from submon.servers import http
from submon.servers.base import Entry, Library, MediaServer, ServerError, ServerInfo, connect

KINDS = ["plex", "jellyfin", "emby"]
MOVIES = Library("1", "Movies", "movie", ("/data/movies", "D:\\Movies"))
SHOWS = Library("2", "Shows", "series", ("/data/shows",))


def library() -> list[FakeLibrary]:
    return [
        FakeLibrary(
            "1", "Movies", "movie", MOVIES.folders,
            [
                FakeTitle(
                    "10", "Amélie", 2001, {"imdb": "tt0211915", "tmdb": "194"},
                    "A <b>shy</b> &amp; kind waitress.",
                    poster="1700000001", background="1700000002",
                    files=("/data/movies/Amelie/a.mkv", "D:\\Movies\\Amelie\\b.mkv"),
                ),
                FakeTitle("11", "Home video", files=("/data/movies/home.mkv",)),
                FakeTitle("12", "Announced", 2030),
            ],
        ),
        FakeLibrary(
            "2", "Shows", "series", SHOWS.folders,
            [
                FakeTitle(
                    "20", "Harbor", 2015, {"tvdb": "555"}, poster="5",
                    episodes=[
                        FakeEpisode("100", 0, 1, ("Making of",), ("/data/shows/H/s00e01.mkv",)),
                        FakeEpisode("101", 1, 1, ("Pilot",), ("/data/shows/H/1.mkv", "/data/shows/H/4k.mkv")),
                        FakeEpisode("102", 1, 2, ("Storm", "Calm"), ("/data/shows/H/2-3.mkv",)),
                        FakeEpisode("103", 1, None, ("Lost reel",), ("/data/shows/H/lost.mkv",)),
                        FakeEpisode("104", None, None, ("Stray",), ("/data/shows/H/stray.mkv",)),
                        FakeEpisode("105", 1, 9, ("Not aired",), ()),
                    ],
                )
            ],
        ),
        FakeLibrary("3", "Music", "music", ("/data/music",)),
    ]  # fmt: skip


@pytest.fixture(params=KINDS)
def fake(request: pytest.FixtureRequest) -> Iterator[FakeMediaServer]:
    with serving(FakeMediaServer(request.param, library())) as server:
        yield server


def client(fake: FakeMediaServer, address: str | None = None, token: str = TOKEN) -> MediaServer:
    return connect(fake.kind, address or fake.address, token)  # type: ignore[arg-type]


def failure(call: Callable[[], object]) -> ServerError:
    with pytest.raises(ServerError) as raised:
        call()
    shown = "".join(traceback.format_exception(raised.value))
    assert TOKEN not in shown + repr(raised.value) + str(raised.value.__context__)
    return raised.value


def test_check(fake: FakeMediaServer) -> None:
    assert client(fake).check() == ServerInfo("Living room", SERVER_ID)


def test_libraries_are_movies_and_shows_only(fake: FakeMediaServer) -> None:
    assert client(fake).libraries() == [MOVIES, SHOWS]


def test_titles(fake: FakeMediaServer) -> None:
    movie, plain, announced = client(fake).titles(MOVIES)
    assert (movie.ref, movie.kind, movie.name, movie.year) == ("10", "movie", "Amélie", 2001)
    assert movie.ids == {"imdb": "tt0211915", "tmdb": "194"}
    assert movie.summary == "A <b>shy</b> &amp; kind waitress."
    assert (plain.year, plain.ids, plain.summary) == (None, {}, None)
    assert (plain.poster, plain.background) == (None, None)
    assert announced.name == "Announced"
    [show] = client(fake).titles(SHOWS)
    assert (show.ref, show.kind, show.name, show.ids) == ("20", "series", "Harbor", {"tvdb": "555"})


def test_movie_entries(fake: FakeMediaServer) -> None:
    assert list(client(fake).entries(MOVIES)) == [
        Entry("/data/movies/Amelie/a.mkv", "10", None, None, None),
        Entry("D:\\Movies\\Amelie\\b.mkv", "10", None, None, None),
        Entry("/data/movies/home.mkv", "11", None, None, None),
    ]


def test_episode_entries(fake: FakeMediaServer) -> None:
    second_name = "Calm" if fake.kind == "plex" else None
    assert list(client(fake).entries(SHOWS)) == [
        Entry("/data/shows/H/s00e01.mkv", "20", 0, 1, "Making of"),
        Entry("/data/shows/H/1.mkv", "20", 1, 1, "Pilot"),
        Entry("/data/shows/H/4k.mkv", "20", 1, 1, "Pilot"),
        Entry("/data/shows/H/2-3.mkv", "20", 1, 2, "Storm"),
        Entry("/data/shows/H/2-3.mkv", "20", 1, 3, second_name),
        Entry("/data/shows/H/lost.mkv", "20", 1, None, "Lost reel"),
        Entry("/data/shows/H/stray.mkv", "20", None, None, "Stray"),
    ]


def test_everything_is_read_with_get_and_the_token_stays_out_of_addresses(fake: FakeMediaServer) -> None:
    server = client(fake)
    server.check()
    for each in server.libraries():
        assert list(server.titles(each))
        assert list(server.entries(each))
    assert {asked.method for asked in fake.asked} == {"GET"}
    assert not any(TOKEN in asked.path + str(asked.query) for asked in fake.asked)


def test_first_contact_does_not_show_the_token(fake: FakeMediaServer) -> None:
    client(fake).check()
    assert TOKEN not in str(fake.asked[0].headers)
    assert TOKEN in str(fake.asked[1].headers)


def many_episodes(count: int) -> list[FakeLibrary]:
    episodes = [FakeEpisode(f"e{n}", 1, n, (f"No. {n}",), (f"/data/shows/{n}.mkv",)) for n in range(count)]
    return [FakeLibrary("2", "Shows", "series", (), [FakeTitle("20", "Long", episodes=episodes)])]


def test_a_large_library_is_read_in_pages(fake: FakeMediaServer) -> None:
    fake.libraries = many_episodes(1201)
    assert [entry.episode for entry in client(fake).entries(SHOWS)] == list(range(1201))
    assert len(fake.asked) == 3


def test_a_server_that_gives_shorter_pages_is_read_to_the_end(fake: FakeMediaServer) -> None:
    fake.libraries = many_episodes(25)
    fake.largest_page = 10
    assert len(list(client(fake).entries(SHOWS))) == 25


def test_an_empty_library_is_empty(fake: FakeMediaServer) -> None:
    fake.libraries = [FakeLibrary("1", "Movies", "movie", ())]
    assert list(client(fake).titles(MOVIES)) == []


def body(answer: Any) -> Any:
    return answer.get("MediaContainer", answer)


def later_page(asked: Asked) -> bool:
    return (asked.query.get("X-Plex-Container-Start") or asked.query.get("StartIndex")) != "0"


def ends_early(asked: Asked, answer: Any) -> Any:
    if later_page(asked):
        body(answer).pop("Metadata", None)
        body(answer).pop("Items", None)
    return answer


def grows(asked: Asked, answer: Any) -> Any:
    if later_page(asked):
        body(answer)["totalSize" if "totalSize" in body(answer) else "TotalRecordCount"] += 1
    return answer


def repeats(asked: Asked, answer: Any) -> Any:
    items = body(answer)["Metadata" if "Metadata" in body(answer) else "Items"]
    if later_page(asked):
        items[0]["ratingKey"] = items[0]["Id"] = "e0" if "SeriesId" in items[0] else "e0-0"
    return answer


def overflows(asked: Asked, answer: Any) -> Any:
    body(answer)["totalSize" if "totalSize" in body(answer) else "TotalRecordCount"] = 5
    return answer


def has_no_total(asked: Asked, answer: Any) -> Any:
    body(answer).pop("totalSize", None)
    body(answer).pop("TotalRecordCount", None)
    return answer


def has_no_id(asked: Asked, answer: Any) -> Any:
    for item in body(answer).get("Metadata") or body(answer).get("Items"):
        item.pop("ratingKey", None)
        item.pop("Id", None)
    return answer


@pytest.mark.parametrize("change", [ends_early, grows, repeats, overflows, has_no_total, has_no_id])
def test_a_list_that_is_not_whole_raises(fake: FakeMediaServer, change: Callable[[Asked, Any], Any]) -> None:
    fake.libraries = many_episodes(25)
    fake.largest_page = 10
    fake.change = change
    assert failure(lambda: list(client(fake).entries(SHOWS))).code == "bad_answer"


LIST_PATH = {"plex": "/library/sections/1/all", "jellyfin": "/Items", "emby": "/Items"}


@pytest.mark.parametrize("chunked", [False, True])
def test_a_server_that_stops_halfway_through_a_page(fake: FakeMediaServer, chunked: bool) -> None:
    whole = b'{"Items": [], "TotalRecordCount": 0, "MediaContainer": {"totalSize": 0}}'
    fake.replies[LIST_PATH[fake.kind]] = Reply(body=whole, sent=30, chunked=chunked)
    assert failure(lambda: list(client(fake).titles(MOVIES))).code == "bad_answer"


@pytest.mark.parametrize(
    "answer",
    [b"[]", b"null", b"{}", b'"x"', b'{"Items": {"a": 1}, "MediaContainer": 3}', b"\xff\xfe",
     b"[" * 200_000]
)  # fmt: skip
def test_an_answer_of_another_shape(fake: FakeMediaServer, answer: bytes) -> None:
    fake.replies[LIST_PATH[fake.kind]] = Reply(body=answer)
    assert failure(lambda: list(client(fake).titles(MOVIES))).code == "bad_answer"


@pytest.mark.parametrize("kind", KINDS)
def test_no_answer_is_not_an_empty_list_of_libraries(kind: str) -> None:
    with serving(FakeMediaServer(kind, library(), old_emby=True, change=lambda asked, answer: None)) as fake:
        assert failure(client(fake).libraries).code == "bad_answer"


def test_wrong_token(fake: FakeMediaServer) -> None:
    server = client(fake, token="another")
    assert failure(server.check).code == "refused"
    assert failure(server.libraries).code == "refused"


@pytest.mark.parametrize("token", ["", "  ", "two words", f"{TOKEN}\nX-Other: 1", f"{TOKEN}é", f'{TOKEN}"'])
def test_token_that_cannot_be_sent(fake: FakeMediaServer, token: str) -> None:
    assert failure(lambda: client(fake, token=token)).code == "refused"
    assert fake.asked == []


def test_token_pasted_with_spaces_around_it(fake: FakeMediaServer) -> None:
    client(fake, token=f" {TOKEN}\n").check()


@pytest.mark.parametrize("other", KINDS)
def test_address_of_another_kind_of_server(fake: FakeMediaServer, other: str) -> None:
    if other == fake.kind:
        return
    error = failure(lambda: connect(other, fake.address, TOKEN).check())  # type: ignore[arg-type]
    assert error.code == "wrong_server"
    assert fake.address in str(error)
    assert not any(TOKEN in str(asked.headers) for asked in fake.asked)


@pytest.mark.parametrize(
    "reply",
    [
        Reply(body=PAGE, type="text/html"),
        Reply(404, PAGE, "text/html"),
        Reply(302, headers={"Location": "/elsewhere"}),
    ],
    ids=["page", "not found", "redirect"],
)
def test_plain_web_page(fake: FakeMediaServer, reply: Reply) -> None:
    fake.replies = dict.fromkeys(["/identity", "/System/Info/Public"], reply)
    assert failure(client(fake).check).code == "wrong_server"
    assert len(fake.asked) == 1


def test_redirects_are_not_followed(fake: FakeMediaServer) -> None:
    fake.replies[LIST_PATH[fake.kind]] = Reply(307, headers={"Location": fake.address + "/elsewhere"})
    assert failure(lambda: list(client(fake).titles(MOVIES))).code == "bad_answer"
    assert len(fake.asked) == 1


@pytest.mark.parametrize("status", [429, 500, 503])
def test_busy(fake: FakeMediaServer, status: int) -> None:
    fake.replies = dict.fromkeys(["/identity", "/System/Info/Public"], Reply(status))
    assert failure(client(fake).check).code == "busy"


def test_unreachable(fake: FakeMediaServer) -> None:
    with serving(FakeMediaServer(fake.kind)) as gone:
        pass
    error = failure(client(gone).check)
    assert error.code == "unreachable"
    assert gone.address in str(error)


def test_address_with_a_path_and_a_trailing_slash(fake: FakeMediaServer) -> None:
    fake.prefix = "/media/tv"
    server = client(fake, address=f" {fake.address}/media/tv/ ")
    assert server.check().id == SERVER_ID
    assert server.libraries() == [MOVIES, SHOWS]


@pytest.mark.parametrize(
    "address",
    ["", "nas:32400", "ftp://nas", "http://", "http://nas:port", "http://[::1", f"http://me:{TOKEN}@nas",
     "http://a b"],
)  # fmt: skip
def test_address_that_is_not_one(address: str) -> None:
    for kind in KINDS:
        assert failure(lambda kind=kind: connect(kind, address, TOKEN).check()).code == "unreachable"


def test_token_pasted_with_the_address_is_dropped(fake: FakeMediaServer) -> None:
    server = client(fake, address=f"{fake.address}/?X-Plex-Token={TOKEN}#!/{TOKEN}")
    server.check()
    assert TOKEN not in fake.asked[0].path + str(fake.asked[0].query)


def test_token_is_absent_from_repr_and_logs(fake: FakeMediaServer, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    server = client(fake)
    server.check()
    titles = list(server.titles(MOVIES))
    failure(lambda: server.image("nonsense", width=100))
    assert caplog.records
    assert TOKEN not in caplog.text + repr(server) + repr(titles)
    assert TOKEN not in "".join(repr(value) for value in vars(server).values())


def test_settings_of_this_machine_do_not_replace_the_token(
    fake: FakeMediaServer, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    (tmp_path / "netrc").write_text("machine 127.0.0.1 login a password b\n")
    monkeypatch.setenv("NETRC", str(tmp_path / "netrc"))
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    assert client(fake).check().id == SERVER_ID


def pictures(fake: FakeMediaServer, content: bytes) -> tuple[str, str]:
    movie = next(client(fake).titles(MOVIES))
    assert movie.poster
    assert movie.background
    assert movie.poster != movie.background
    fake.images = {movie.poster: content, movie.background: content}
    return movie.poster, movie.background


@pytest.mark.parametrize(
    "content", [JPEG, b"\x89PNG\r\n\x1a\nrest", b"RIFF\x10\0\0\0WEBPVP8 "], ids=["jpeg", "png", "webp"]
)
def test_image(fake: FakeMediaServer, content: bytes) -> None:
    for ref in pictures(fake, content):
        assert client(fake).image(ref, width=300) == content
        assert "300" in fake.asked[-1].query.values()


@pytest.mark.parametrize("content", [PAGE, b"", b"GIF89a", b"RIFF\x10\0\0\0WAVEfmt ", b"<svg/>"])
def test_what_is_not_an_image(fake: FakeMediaServer, content: bytes) -> None:
    ref, _ = pictures(fake, content)
    assert failure(lambda: client(fake).image(ref, width=300)).code == "bad_answer"


def test_image_that_is_too_large(fake: FakeMediaServer) -> None:
    ref, _ = pictures(fake, JPEG + bytes(http.IMAGE_LIMIT - len(JPEG)))
    assert len(client(fake).image(ref, width=300)) == 10 * 1024 * 1024
    pictures(fake, JPEG + bytes(http.IMAGE_LIMIT))
    assert failure(lambda: client(fake).image(ref, width=300)).code == "bad_answer"


@pytest.mark.parametrize(
    "ref", ["", "/", "http://elsewhere/a.jpg", "//elsewhere/a", "/library/../a", "../a/Primary/b"]
)
def test_image_ref_of_another_server(fake: FakeMediaServer, ref: str) -> None:
    assert failure(lambda: client(fake).image(ref, width=300)).code == "bad_answer"
    assert fake.asked == []


def test_answer_that_is_too_large(fake: FakeMediaServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http, "JSON_LIMIT", 100)
    assert failure(lambda: list(client(fake).titles(MOVIES))).code == "bad_answer"


def test_answer_that_trickles_in(fake: FakeMediaServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http, "TIME_LIMIT", 0.3)
    fake.replies[LIST_PATH[fake.kind]] = Reply(body=b" " * 1000, pause=0.02)
    assert failure(lambda: list(client(fake).titles(MOVIES))).code == "busy"


def test_answer_that_pauses(fake: FakeMediaServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http, "SILENCE_LIMIT", 0.1)
    fake.replies[LIST_PATH[fake.kind]] = Reply(body=b" " * 10, pause=2)
    assert failure(lambda: list(client(fake).titles(MOVIES))).code == "busy"


@pytest.mark.parametrize(
    "change",
    [
        {"name": "Amelie"}, {"year": 2002}, {"ids": {"imdb": "tt0211915"}}, {"summary": "Other"},
        {"poster": "1700000009"}, {"background": "1700000009"},
    ],
    ids=lambda change: next(iter(change)),
)  # fmt: skip
def test_version_changes_with_what_is_shown(fake: FakeMediaServer, change: dict[str, Any]) -> None:
    before = next(client(fake).titles(MOVIES)).version
    assert next(client(fake).titles(MOVIES)).version == before
    vars(fake.libraries[0].titles[0]).update(change)
    assert next(client(fake).titles(MOVIES)).version != before


def test_ids_that_are_not_ids_are_left_out(fake: FakeMediaServer) -> None:
    fake.libraries[0].titles[0].ids = {"imdb": "../../x", "tmdb": "", "tvdb": "12"}
    assert next(client(fake).titles(MOVIES)).ids == {"tvdb": "12"}


def test_text_that_cannot_be_stored_is_repaired(fake: FakeMediaServer) -> None:
    fake.libraries[0].titles[0].name = "Bad \ud800 name"
    assert next(client(fake).titles(MOVIES)).name == "Bad ? name"


def plex_change(name: str, value: object) -> Callable[[Asked, Any], Any]:
    def change(asked: Asked, answer: Any) -> Any:
        answer["MediaContainer"]["Metadata"][0][name] = value
        return answer

    return change


@pytest.mark.parametrize(
    ("guid", "ids"),
    [
        ("com.plexapp.agents.imdb://tt0211915?lang=en", {"imdb": "tt0211915"}),
        ("com.plexapp.agents.themoviedb://194?lang=en", {"tmdb": "194"}),
        ("com.plexapp.agents.thetvdb://555/1/2?lang=en", {"tvdb": "555"}),
        ("local://9", {}),
    ],
)
def test_plex_ids_from_an_old_agent(guid: str, ids: dict[str, str]) -> None:
    fake = FakeMediaServer("plex", library(), change=plex_change("guid", guid))
    fake.libraries[0].titles[0].ids = {}
    with serving(fake):
        assert next(client(fake).titles(MOVIES)).ids == ids


def test_plex_version_changes_when_plex_updates_the_title() -> None:
    with serving(FakeMediaServer("plex", library())) as fake:
        before = next(client(fake).titles(MOVIES)).version
        fake.libraries[0].titles[0].updated += 1
        assert next(client(fake).titles(MOVIES)).version != before


def test_plex_artwork_that_is_not_its_own_is_ignored() -> None:
    change = plex_change("thumb", f"https://elsewhere/a.jpg?X-Plex-Token={TOKEN}")
    with serving(FakeMediaServer("plex", library(), change=change)) as fake:
        assert next(client(fake).titles(MOVIES)).poster is None


def test_emby_before_it_had_a_paged_library_list() -> None:
    with serving(FakeMediaServer("emby", library(), old_emby=True)) as fake:
        assert client(fake).libraries() == [MOVIES, SHOWS]


def emby_change(**values: object) -> Callable[[Asked, Any], Any]:
    def change(asked: Asked, answer: Any) -> Any:
        for item in answer["Items"]:
            item.update(values)
        return answer

    return change


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_versions_listed_as_items_of_their_own_are_read_once(kind: str) -> None:
    files = ("/data/a.mkv", "/data/a-4k.mkv")
    episodes = [FakeEpisode(id, 1, 1, ("Pilot",), files) for id in ("100", "101")]
    libraries = [
        FakeLibrary("1", "Movies", "movie", (), [FakeTitle(id, "A", files=files) for id in ("10", "11")]),
        FakeLibrary("2", "Shows", "series", (), [FakeTitle("20", "S", episodes=episodes)]),
    ]
    with serving(FakeMediaServer(kind, libraries)) as fake:
        assert [(entry.file, entry.title_ref) for entry in client(fake).entries(MOVIES)] == [
            (file, "10") for file in files
        ]
        assert [entry.file for entry in client(fake).entries(SHOWS)] == list(files)


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
@pytest.mark.parametrize(
    "values",
    [
        {"MediaSources": [{"Protocol": "Http", "Path": "http://elsewhere/a.mkv"}]},
        {"MediaSources": None},
        {"SeriesId": None},
    ],
    ids=["stream", "no source", "no series"],
)
def test_items_without_a_file_or_a_series_are_skipped(kind: str, values: dict[str, object]) -> None:
    with serving(FakeMediaServer(kind, many_episodes(2), change=emby_change(**values))) as fake:
        assert list(client(fake).entries(SHOWS)) == []


@pytest.mark.parametrize("last", [0, 1, 2_000_000_000, "x"])
def test_impossible_last_episode_is_ignored(last: object) -> None:
    change = emby_change(IndexNumber=1, IndexNumberEnd=last)
    with serving(FakeMediaServer("jellyfin", many_episodes(1), change=change)) as fake:
        assert [entry.episode for entry in client(fake).entries(SHOWS)] == [1]
