import logging
import traceback
from collections.abc import Callable, Iterator
from itertools import islice
from time import monotonic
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
from submon.servers.base import (
    Entry,
    LeftOut,
    Library,
    MediaServer,
    Newest,
    ServerError,
    ServerInfo,
    Size,
    connect,
)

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
    assert (movie.ref, movie.name, movie.year) == ("10", "Amélie", 2001)
    assert movie.ids == {"imdb": "tt0211915", "tmdb": "194"}
    assert movie.summary == "A <b>shy</b> &amp; kind waitress."
    assert (plain.year, plain.ids, plain.summary) == (None, {}, None)
    assert (plain.poster, plain.background) == (None, None)
    assert announced.name == "Announced"
    [show] = client(fake).titles(SHOWS)
    assert (show.ref, show.name, show.ids) == ("20", "Harbor", {"tvdb": "555"})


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
    # The last one finds nothing after the end.
    assert len(fake.asked) == 4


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


def rows(answer: Any) -> list[Any]:
    return body(answer).get("Metadata") or body(answer).get("Items") or []


def item_id(item: Any) -> str:
    return str(item.get("ratingKey") or item["Id"]).removesuffix("-0")


def leave_out(answer: Any, *ids: str) -> Any:
    items = rows(answer)
    items[:] = [item for item in items if item_id(item) not in ids]
    return answer


def add_to_total(answer: Any, count: int) -> Any:
    name = "totalSize" if "totalSize" in body(answer) else "TotalRecordCount"
    # Emby's 0 after the end is no count.
    if body(answer)[name]:
        body(answer)[name] += count
    return answer


def first_page(asked: Asked) -> bool:
    return not later_page(asked)


def grows(asked: Asked, answer: Any) -> Any:
    return add_to_total(answer, 1) if later_page(asked) else answer


def shows_nothing(asked: Asked, answer: Any) -> Any:
    return leave_out(answer, *(f"e{n}" for n in range(25)))


def counts_too_many_to_read(asked: Asked, answer: Any) -> Any:
    return add_to_total(answer, 10**12)


def has_no_total(asked: Asked, answer: Any) -> Any:
    body(answer).pop("totalSize", None)
    body(answer).pop("TotalRecordCount", None)
    return answer


def has_no_id(asked: Asked, answer: Any) -> Any:
    for item in rows(answer):
        item.pop("ratingKey", None)
        item.pop("Id", None)
    return answer


@pytest.mark.parametrize(
    "change",
    [grows, shows_nothing, counts_too_many_to_read, has_no_total, has_no_id],
)
def test_a_list_that_cannot_be_trusted_raises(
    fake: FakeMediaServer, change: Callable[[Asked, Any], Any]
) -> None:
    fake.libraries = many_episodes(25)
    fake.largest_page = 10
    fake.change = change
    assert failure(lambda: next(client(fake).entries(SHOWS))).code == "bad_answer"


def in_each_pass(*changes: Callable[[Any], Any]) -> Callable[[Asked, Any], Any]:
    passes = 0

    def change(asked: Asked, answer: Any) -> Any:
        nonlocal passes
        passes += first_page(asked)
        return changes[passes - 1](answer)

    return change


@pytest.mark.parametrize(
    "changes",
    [
        (lambda answer: leave_out(answer, "e3"), lambda answer: leave_out(answer, "e4")),
        (lambda answer: leave_out(answer, "e3"), lambda answer: answer),
        (lambda answer: leave_out(answer, "e3"), lambda answer: add_to_total(leave_out(answer, "e3"), 1)),
    ],
    ids=["other item", "item is back", "other total"],
)
def test_a_list_that_differs_when_read_again_raises(
    fake: FakeMediaServer, changes: tuple[Callable[[Any], Any], ...]
) -> None:
    fake.libraries = many_episodes(25)
    fake.change = in_each_pass(*changes)
    assert failure(lambda: next(client(fake).entries(SHOWS))).code == "bad_answer"


@pytest.mark.parametrize("largest_page", [7, 1000])
@pytest.mark.parametrize("count", [25, 1201])
def test_items_the_server_always_leaves_out_are_counted(
    fake: FakeMediaServer, largest_page: int, count: int
) -> None:
    fake.libraries = many_episodes(count)
    fake.largest_page = largest_page
    fake.change = lambda asked, answer: leave_out(answer, "e3", "e6", "e24")
    server = client(fake)
    assert [entry.episode for entry in server.entries(SHOWS)] == [
        n for n in range(count) if n not in (3, 6, 24)
    ]
    assert server.unaccounted(SHOWS) == 3
    fake.change = lambda asked, answer: answer
    assert len(list(server.entries(SHOWS))) == count
    assert server.unaccounted(SHOWS) == 0


def test_an_empty_page_does_not_hide_the_rest_of_its_range(fake: FakeMediaServer) -> None:
    fake.libraries = many_episodes(30)
    fake.largest_page = 5
    fake.change = lambda asked, answer: leave_out(answer, *(f"e{n}" for n in range(10, 15)))
    server = client(fake)
    assert [entry.episode for entry in server.entries(SHOWS)] == [*range(10), *range(15, 30)]
    assert server.unaccounted(SHOWS) == 5


@pytest.mark.parametrize("total", [0, 1, 700, None])
def test_the_total_of_an_empty_page_after_the_end_says_nothing(
    fake: FakeMediaServer, total: int | None
) -> None:
    def change(asked: Asked, answer: Any) -> Any:
        if not rows(answer):
            body(answer)["TotalRecordCount" if "Items" in answer else "totalSize"] = total
        return answer

    fake.change = change
    server = client(fake)
    assert len(list(server.titles(MOVIES))) == 3
    assert server.unaccounted(MOVIES) == 0


@pytest.mark.parametrize(("total", "is_read"), [(0, True), (31, False), (None, False)])
def test_the_total_of_an_empty_page_before_the_end(
    fake: FakeMediaServer, total: int | None, is_read: bool
) -> None:
    fake.libraries = many_episodes(30)
    fake.largest_page = 5

    def change(asked: Asked, answer: Any) -> Any:
        leave_out(answer, *(f"e{n}" for n in range(10, 15)))
        start = asked.query.get("X-Plex-Container-Start") or asked.query["StartIndex"]
        if start == "10":
            body(answer)["TotalRecordCount" if "Items" in answer else "totalSize"] = total
        return answer

    fake.change = change
    entries = client(fake).entries(SHOWS)
    if is_read:
        assert len(list(entries)) == 25
    else:
        assert failure(lambda: next(entries)).code == "bad_answer"


def test_more_items_left_out_than_fit_on_a_page(fake: FakeMediaServer) -> None:
    fake.libraries = many_episodes(60)
    fake.largest_page = 10
    fake.change = lambda asked, answer: leave_out(
        answer, *(f"e{n}" for n in range(60) if n % 10 in (3, 4, 5))
    )
    server = client(fake)
    assert [entry.episode for entry in server.entries(SHOWS)] == [
        n for n in range(60) if n % 10 not in (3, 4, 5)
    ]
    assert server.unaccounted(SHOWS) == 18


def test_a_total_far_too_high_costs_few_requests(fake: FakeMediaServer) -> None:
    fake.change = lambda asked, answer: add_to_total(answer, 100_000)
    assert len(list(client(fake).titles(MOVIES))) == 3
    assert len(fake.asked) < 1000


@pytest.mark.parametrize("missing", [5, 20, 24])
@pytest.mark.parametrize("largest_page", [10, 1000])
def test_a_total_that_is_always_too_low(fake: FakeMediaServer, missing: int, largest_page: int) -> None:
    fake.libraries = many_episodes(25)
    fake.largest_page = largest_page
    fake.change = lambda asked, answer: add_to_total(answer, -missing)
    server = client(fake)
    assert [entry.episode for entry in server.entries(SHOWS)] == list(range(25))
    assert server.unaccounted(SHOWS) == 0


def test_items_after_a_total_that_is_too_low_and_an_empty_page(fake: FakeMediaServer) -> None:
    fake.libraries = many_episodes(30)
    fake.largest_page = 5
    left_out = [f"e{n}" for n in range(10, 15)]
    fake.change = lambda asked, answer: add_to_total(leave_out(answer, *left_out), -15)
    entries = client(fake).entries(SHOWS)
    assert [entry.episode for entry in entries] == [*range(10), *range(15, 30)]


@pytest.mark.parametrize("later", ["other items", "other total"])
def test_a_list_with_too_low_a_total_that_changes(fake: FakeMediaServer, later: str) -> None:
    fake.libraries = many_episodes(25)
    fake.change = in_each_pass(
        lambda answer: add_to_total(answer, -5),
        lambda answer: (
            add_to_total(answer, -4) if later == "other total" else add_to_total(leave_out(answer, "e24"), -5)
        ),
    )
    assert failure(lambda: next(client(fake).entries(SHOWS))).code == "bad_answer"


def test_a_list_without_an_end(fake: FakeMediaServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http, "MOST_ITEMS", 20)
    fake.libraries = many_episodes(25)
    fake.largest_page = 10
    fake.change = lambda asked, answer: add_to_total(answer, -10)
    assert failure(lambda: next(client(fake).entries(SHOWS))).code == "bad_answer"


def test_a_server_that_repeats_its_last_page(fake: FakeMediaServer) -> None:
    whole = None

    def repeat(asked: Asked, answer: Any) -> Any:
        nonlocal whole
        whole = whole or answer
        return whole

    fake.libraries = many_episodes(25)
    fake.change = repeat
    assert len(list(client(fake).entries(SHOWS))) == 25
    assert len(fake.asked) == 2


def test_a_total_that_is_always_too_high(fake: FakeMediaServer) -> None:
    fake.change = lambda asked, answer: add_to_total(answer, 700)
    server = client(fake)
    assert len(list(server.titles(MOVIES))) == 3
    assert server.unaccounted(MOVIES) == 700
    assert len(list(server.entries(MOVIES))) == 3
    assert server.unaccounted(MOVIES) == 700


@pytest.mark.parametrize("short", ["titles", "entries"])
def test_short_list_of_titles_or_of_entries_is_noticed(fake: FakeMediaServer, short: str) -> None:
    """Of a movie library both lists have the same items, and only one of them may be short."""
    server = client(fake)
    for name, read in (("titles", server.titles), ("entries", server.entries)):
        extra = 2 if name == short else 0
        fake.change = lambda asked, answer, extra=extra: add_to_total(answer, extra)
        list(read(MOVIES))
    assert server.unaccounted(MOVIES) == 2


def test_equal_names_that_make_an_item_come_twice(fake: FakeMediaServer) -> None:
    fake.libraries = many_episodes(25)
    fake.largest_page = 10

    def swap(asked: Asked, answer: Any) -> Any:
        for item in rows(answer):
            if item_id(item) == "e10":
                item.update({"ratingKey": "e9-0"} if "ratingKey" in item else {"Id": "e9"})
        return answer

    fake.change = swap
    server = client(fake)
    assert [entry.episode for entry in server.entries(SHOWS)] == [n for n in range(25) if n != 10]
    assert server.unaccounted(SHOWS) == 1


def test_plex_total_in_a_header() -> None:
    with serving(FakeMediaServer("plex", many_episodes(501), total_in_header=True)) as fake:
        assert len(list(client(fake).entries(SHOWS))) == 501


def test_the_size_of_a_library_costs_a_page_of_one_for_each_number(fake: FakeMediaServer) -> None:
    fake.libraries = [library()[0], *many_episodes(1201)]
    server = client(fake)
    assert server.size(MOVIES, within=5) == Size(3, None)
    assert server.size(SHOWS, within=5) == Size(1, 1201)
    sizes = [asked.query.get("X-Plex-Container-Size") or asked.query["Limit"] for asked in fake.asked]
    assert sizes == ["1", "1", "1"]


def test_the_size_of_an_empty_library(fake: FakeMediaServer) -> None:
    fake.libraries = [FakeLibrary("1", "Movies", "movie", ()), FakeLibrary("2", "Shows", "series", ())]
    assert client(fake).size(MOVIES, within=5) == Size(0, None)
    assert client(fake).size(SHOWS, within=5) == Size(0, 0)


def test_the_size_from_the_header_of_plex() -> None:
    with serving(FakeMediaServer("plex", many_episodes(501), total_in_header=True)) as fake:
        assert client(fake).size(SHOWS, within=5) == Size(1, 501)


def counts_none_but_shows_one(asked: Asked, answer: Any) -> Any:
    return add_to_total(answer, -body(answer).get("totalSize", body(answer).get("TotalRecordCount")))


def counts_with_a_word(asked: Asked, answer: Any) -> Any:
    name = "totalSize" if "totalSize" in body(answer) else "TotalRecordCount"
    body(answer)[name] = "many"
    return answer


def only_for_episodes(change: Callable[[Asked, Any], Any]) -> Callable[[Asked, Any], Any]:
    def apply(asked: Asked, answer: Any) -> Any:
        episodes = asked.query.get("type") == "4" or asked.query.get("IncludeItemTypes") == "Episode"
        return change(asked, answer) if episodes else answer

    return apply


@pytest.mark.parametrize(
    "change",
    [has_no_total, counts_too_many_to_read, counts_none_but_shows_one, counts_with_a_word, shows_nothing],
)
def test_a_total_that_is_missing_or_wrong_gives_no_size(
    fake: FakeMediaServer, change: Callable[[Asked, Any], Any]
) -> None:
    fake.libraries = many_episodes(25)
    fake.change = only_for_episodes(change)
    assert client(fake).size(SHOWS, within=5) is None


def test_the_size_has_a_time_limit_of_its_own(fake: FakeMediaServer) -> None:
    listed = "/library/sections/1/all" if fake.kind == "plex" else "/Items"
    fake.replies[listed] = Reply(body=b"{" + b" " * 1000, pause=0.05)
    server = client(fake)
    begin = monotonic()
    assert failure(lambda: server.size(MOVIES, within=0.3)).code == "busy"
    assert monotonic() - begin < 2
    fake.replies.clear()
    assert len(list(server.entries(MOVIES))) == 3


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
    ("kind", "path", "answer"),
    [
        ("plex", "/identity", b'{"MediaContainer": {"size": 0}}'),
        ("emby", "/System/Info/Public", b'{"ServerName": "A", "Id": "1", "ProductName": "Other"}'),
    ],
)
def test_token_is_not_sent_to_a_server_of_no_known_kind(kind: str, path: str, answer: bytes) -> None:
    with serving(FakeMediaServer(kind, library(), replies={path: Reply(body=answer)})) as fake:
        assert failure(client(fake).check).code == "wrong_server"
        assert len(fake.asked) == 1


@pytest.mark.parametrize("product", ["", "Emby Server"])
def test_product_names_of_emby(product: str) -> None:
    def named(asked: Asked, answer: Any) -> Any:
        return answer | {"ProductName": product}

    with serving(FakeMediaServer("emby", library(), change=named)) as fake:
        assert client(fake).check().id == SERVER_ID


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


def test_the_body_of_a_redirect_is_not_read(fake: FakeMediaServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http, "JSON_LIMIT", 100)
    body = b" " * 1000
    fake.replies[LIST_PATH[fake.kind]] = Reply(302, body, headers={"Location": "/elsewhere"}, pause=0.01)
    start = monotonic()
    error = failure(lambda: list(client(fake).titles(MOVIES)))
    assert monotonic() - start < 3
    assert error.code == "bad_answer"
    assert "another address" in str(error)


@pytest.mark.parametrize("location", ["http://[::1", "/caf\xe9", ""])
def test_a_redirect_to_no_address(fake: FakeMediaServer, location: str) -> None:
    fake.replies[LIST_PATH[fake.kind]] = Reply(302, headers={"Location": location})
    assert "another address" in str(failure(lambda: list(client(fake).titles(MOVIES))))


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


RESIZER = "/photo/:/transcode"


@pytest.mark.parametrize("content", [PAGE, b"", b"GIF89a", b"RIFF\x10\0\0\0WAVEfmt ", b"<svg/>"])
def test_what_is_not_an_image(fake: FakeMediaServer, content: bytes) -> None:
    ref, _ = pictures(fake, content)
    assert failure(lambda: client(fake).image(ref, width=300)).code == "bad_answer"


@pytest.mark.parametrize("reply", [Reply(401), Reply(404), Reply(500), Reply(body=PAGE)])
def test_plex_gives_the_whole_image_when_it_does_not_resize(reply: Reply) -> None:
    with serving(FakeMediaServer("plex", library(), replies={RESIZER: reply})) as fake:
        ref, _ = pictures(fake, JPEG)
        assert client(fake).image(ref, width=300) == JPEG
        assert [asked.path for asked in fake.asked[-2:]] == [RESIZER, ref]
        assert not any(TOKEN in asked.path + str(asked.query) for asked in fake.asked)
        fake.images[ref] = JPEG + bytes(http.IMAGE_LIMIT)
        assert failure(lambda: client(fake).image(ref, width=300)).code == "bad_answer"


def test_a_refused_image_is_not_a_refused_token(fake: FakeMediaServer) -> None:
    ref, _ = pictures(fake, JPEG)
    path = f"/Items/{'/Images/'.join(ref.split('/')[:2])}"
    fake.replies = dict.fromkeys([RESIZER, ref, path], Reply(401))
    assert failure(lambda: client(fake).image(ref, width=300)).code == "bad_answer"
    assert failure(lambda: client(fake, token="another").image(ref, width=300)).code == "refused"


def test_image_that_is_too_large(fake: FakeMediaServer) -> None:
    ref, _ = pictures(fake, JPEG + bytes(http.IMAGE_LIMIT - len(JPEG)))
    assert len(client(fake).image(ref, width=300)) == 5 * 1024 * 1024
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
        for item in rows(answer)[:1]:
            item[name] = value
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
    ],
    ids=["stream", "no source"],
)
def test_items_without_a_file_are_skipped(kind: str, values: dict[str, object]) -> None:
    with serving(FakeMediaServer(kind, many_episodes(2), change=emby_change(**values))) as fake:
        assert list(client(fake).entries(SHOWS)) == []


def without_a_show(*numbers: int) -> Callable[[Asked, Any], Any]:
    def change(asked: Asked, answer: Any) -> Any:
        for number, item in enumerate(rows(answer)):
            for name in ("SeriesId", "grandparentRatingKey") if number in numbers else ():
                item.pop(name, None)
        return answer

    return change


def test_an_episode_without_a_show_is_skipped(fake: FakeMediaServer) -> None:
    fake.libraries = many_episodes(2)
    fake.change = without_a_show(0)
    assert [entry.episode for entry in client(fake).entries(SHOWS)] == [1]
    fake.change = without_a_show(0, 1)
    assert failure(lambda: next(client(fake).entries(SHOWS))).code == "bad_answer"


def test_videos_in_parts(fake: FakeMediaServer) -> None:
    fake.libraries[0].titles[0].later_parts = ("/data/movies/Amelie/a-cd2.mkv",)
    fake.libraries[1].titles[0].episodes[2].later_parts = ("/data/shows/H/pt2.mkv", "/data/shows/H/pt3.mkv")
    movies = {entry.file: entry for entry in client(fake).entries(MOVIES)}
    assert len(movies) == 4
    assert movies["/data/movies/Amelie/a-cd2.mkv"].title_ref == "10"
    episodes = list(client(fake).entries(SHOWS))
    for file in ("/data/shows/H/2-3.mkv", "/data/shows/H/pt2.mkv", "/data/shows/H/pt3.mkv"):
        found = [(entry.title_ref, entry.season, entry.episode) for entry in episodes if entry.file == file]
        assert found == [("20", 1, 2), ("20", 1, 3)]
    assert len(episodes) == 11


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_parts_the_server_counts_but_does_not_list(kind: str) -> None:
    with serving(FakeMediaServer(kind, library())) as fake:
        film = fake.libraries[0].titles[0]
        film.later_parts, film.parts_left_out = ("/data/movies/Amelie/a-cd2.mkv",), 2
        fake.libraries[1].titles[0].episodes[0].parts_left_out = 1
        server = client(fake)
        for each, missing in ((MOVIES, 2), (SHOWS, 1)):
            assert list(server.entries(each))
            assert server.unaccounted(each) == missing


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_a_later_part_without_a_file_is_unaccounted(kind: str) -> None:
    fake = FakeMediaServer(kind, library())
    fake.libraries[0].titles[0].later_parts = ("/data/movies/Amelie/a-cd2.mkv", "")
    with serving(fake):
        server = client(fake)
        assert len(list(server.entries(MOVIES))) == 4
        assert server.unaccounted(MOVIES) == 1


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_files_of_one_item(kind: str) -> None:
    libraries = many_episodes(1)
    [episode] = libraries[0].titles[0].episodes
    with serving(FakeMediaServer(kind, libraries)) as fake:
        episode.files = tuple(f"/data/shows/{n % 100}.mkv" for n in range(5000))
        entries = list(client(fake).entries(SHOWS))
        assert [entry.file for entry in entries] == [f"/data/shows/{n}.mkv" for n in range(100)]
        episode.files += ("/data/shows/100.mkv",)
        assert failure(lambda: list(client(fake).entries(SHOWS))).code == "bad_answer"


def test_a_library_emby_counts_but_does_not_list_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    with serving(FakeMediaServer("emby", library())) as fake:
        assert client(fake).libraries() == [MOVIES, SHOWS]
        assert caplog.records == []
        fake.change = lambda asked, answer: add_to_total(answer, 2)
        assert client(fake).libraries() == [MOVIES, SHOWS]
    assert "2 libraries" in caplog.text


def test_libraries_that_are_left_out_are_named(fake: FakeMediaServer) -> None:
    fake.libraries.append(FakeLibrary("4", "Everything", "", ("/data/all",)))
    assert client(fake).libraries() == [MOVIES, SHOWS]
    # Plex has no libraries of mixed content.
    everything = LeftOut("Everything", "other_kind" if fake.kind == "plex" else "mixed")
    assert client(fake).left_out() == [LeftOut("Music", "other_kind"), everything]


def numbers(files: list[str]) -> list[int]:
    return [int(file.split("/")[-1].removesuffix(".mkv")) for file in files]


def test_a_sample_of_a_large_library_takes_a_few_short_requests(fake: FakeMediaServer) -> None:
    fake.libraries = many_episodes(50_000)
    pages = list(islice(client(fake).sample_files(SHOWS), http.SAMPLE_PAGES))
    expected = [start + n for start in range(0, 50_000, 10_000) for n in range(100)]
    assert numbers([file for page in pages for file in page]) == expected
    assert len(fake.asked) == 5


@pytest.mark.parametrize("largest_page", [60, 1000])
@pytest.mark.parametrize("count", [0, 1, 100, 101, 499, 501, 3210])
def test_a_sample_goes_on_until_it_has_every_file(
    fake: FakeMediaServer, count: int, largest_page: int
) -> None:
    fake.libraries = many_episodes(count)
    fake.largest_page = largest_page
    pages = list(client(fake).sample_files(SHOWS))
    assert {number for page in pages for number in numbers(page)} == set(range(count))
    assert len(fake.asked) < 15 + count / 40


def test_a_sample_reaches_every_part_of_the_list_early(fake: FakeMediaServer) -> None:
    fake.libraries = many_episodes(20_000)
    pages = islice(client(fake).sample_files(SHOWS), http.SAMPLE_PAGES + 8)
    thousands = {number // 1000 for page in pages for number in numbers(page)}
    assert len(thousands) >= 8
    assert max(thousands) >= 17


def test_a_sample_has_what_the_server_does_not_count(fake: FakeMediaServer) -> None:
    fake.libraries = many_episodes(700)
    fake.change = lambda asked, answer: add_to_total(answer, -150)
    assert len({file for page in client(fake).sample_files(SHOWS) for file in page}) == 700


@pytest.mark.parametrize("more", [10**15 - 30, 21])
def test_a_sample_of_a_list_that_is_too_long(
    fake: FakeMediaServer, monkeypatch: pytest.MonkeyPatch, more: int
) -> None:
    if more == 21:
        monkeypatch.setattr(http, "MOST_ITEMS", 20)
    fake.libraries = many_episodes(3)
    fake.change = lambda asked, answer: add_to_total(answer, more)
    assert failure(lambda: next(client(fake).sample_files(SHOWS))).code == "bad_answer"


def test_a_sample_of_a_list_without_an_end(fake: FakeMediaServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http, "MOST_ITEMS", 300)
    fake.libraries = many_episodes(700)
    fake.largest_page = 100
    fake.change = lambda asked, answer: add_to_total(answer, -600)
    pages = client(fake).sample_files(SHOWS)
    assert failure(lambda: list(pages)).code == "bad_answer"
    assert len(fake.asked) <= 5


def test_a_sample_of_movies_has_the_files_of_every_version(fake: FakeMediaServer) -> None:
    files = ["/data/movies/Amelie/a.mkv", "D:\\Movies\\Amelie\\b.mkv", "/data/movies/home.mkv"]
    assert next(client(fake).sample_files(MOVIES)) == files


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        (" HTTP://Media.Local:8096/ ", "http://media.local:8096"),
        ("http://media.local:80/Jellyfin/?api_key=x#y", "http://media.local/Jellyfin"),
        ("https://media.local:443", "https://media.local"),
        ("https://media.local:80", "https://media.local:80"),
        ("https://media.local:", "https://media.local"),
        ("http://[::1]:80", "http://[::1]"),
    ],
)
def test_an_address_has_one_form(typed: str, stored: str) -> None:
    assert http.clean_address(typed) == stored
    assert http.clean_address(stored) == stored


def test_all_requests_together_end_within_the_given_time(fake: FakeMediaServer) -> None:
    slow = Reply(body=b"{" + b" " * 1000, pause=0.05)
    fake.replies = dict.fromkeys(("/library/sections", "/Library/VirtualFolders/Query"), slow)
    fake.replies["/Library/VirtualFolders"] = slow
    server = connect(fake.kind, fake.address, TOKEN, within=0.5)  # type: ignore[arg-type]
    begin = monotonic()
    assert failure(server.libraries).code == "busy"
    asked = len(fake.asked)
    assert failure(server.libraries).code == "busy"
    assert monotonic() - begin < 2
    assert len(fake.asked) == asked


@pytest.mark.parametrize("reply", [Reply(body=b"{}"), Reply(302), Reply(body=b"{", sent=1)])
def test_emby_uses_the_older_library_list_only_when_the_other_is_missing(reply: Reply) -> None:
    query = "/Library/VirtualFolders/Query"
    with serving(FakeMediaServer("emby", library(), old_emby=True, replies={query: reply})) as fake:
        assert failure(client(fake).libraries).code == "bad_answer"
        assert [asked.path for asked in fake.asked] == [query]


@pytest.mark.parametrize("last", [0, 1, 2_000_000_000, "x"])
def test_impossible_last_episode_is_ignored(last: object) -> None:
    change = emby_change(IndexNumber=1, IndexNumberEnd=last)
    with serving(FakeMediaServer("jellyfin", many_episodes(1), change=change)) as fake:
        assert [entry.episode for entry in client(fake).entries(SHOWS)] == [1]


def test_newest_first(fake: FakeMediaServer) -> None:
    fake.sizes = {"/data/movies/home.mkv": 70, "/data/movies/Amelie/a.mkv": 5}
    server = client(fake)
    before = len(fake.asked)
    assert server.newest(MOVIES) == [
        Newest("/data/movies/home.mkv", 70),
        Newest("/data/movies/Amelie/a.mkv", 5),
        Newest("D:\\Movies\\Amelie\\b.mkv", None),
    ]
    assert len(fake.asked) == before + 1
    files = [each.file for each in server.newest(SHOWS, 2)]
    assert files[0] == "/data/shows/H/stray.mkv"
