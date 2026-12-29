import logging
import os
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import batched
from typing import Any

from sqlalchemy import ColumnElement, delete, func, insert, or_, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from submon.db.engine import lock_writes
from submon.db.models import (
    Actor,
    Episode,
    Event,
    EventKind,
    Identity,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    Root,
    TitleKey,
)
from submon.db.models import MediaServer as MediaServerRow
from submon.extensions import VIDEOS
from submon.kinds import MediaKind
from submon.library.folders import to_relative
from submon.library.identity import Group, Known, Offer, Spot, resolve
from submon.library.server_subtitles import store_listed
from submon.library.walk import Rules, extras_beside_films
from submon.names.fold import fold
from submon.servers.base import (
    ID_FORMS,
    Entry,
    Library,
    MediaServer,
    ServerError,
    ServerSubtitle,
    Title,
    another_server,
    must_be,
)

_log = logging.getLogger(__name__)

_ROWS_AT_ONCE = 1000
_TITLES_AT_ONCE = 100


@dataclass(frozen=True)
class CatalogResult:
    known: int
    unknown: int
    not_on_disk: int
    """Videos the server lists in SubMon's folders that no scan has found there."""
    unaccounted: int
    """Items the server counts but did not list."""


def read_catalog(
    sessions: sessionmaker[Session], server: MediaServer, *, stop: Callable[[], bool]
) -> CatalogResult:
    """Learns from the media server what the scanned videos are.

    Raises ServerError when a library could not be read, after storing what the others say. What was known
    about the videos of that library stays as it was. When the server is not the connected one, nothing is
    stored: another server may use the same numbers for other libraries. That is asked before and after
    everything is read, so only one that answers in between and is gone again would not be noticed.

    Everything is stored in one transaction, so nobody else can write meanwhile and stopping leaves nothing
    half done.
    """
    id = server.check().id
    with sessions() as db:
        _refuse_another(db, id)
        wanted = set(db.scalars(select(Root.library_id)))
    libraries = server.libraries()
    answer = _read(server, [library for library in libraries if library.id in wanted], stop)
    not_on_disk = 0
    if not stop():
        _confirm(server, id, answer)
        _note_gone(sessions, id, {library.id for library in libraries})
        if answer.lists:
            not_on_disk = _store(sessions, id, answer, stop)
    if answer.problem:
        raise answer.problem
    with sessions() as db:
        present = select(MediaFile.identity, func.count()).where(MediaFile.missing_since.is_(None))
        counts = dict(db.execute(present.group_by(MediaFile.identity)).all())
    result = CatalogResult(
        known=counts.get(Identity.KNOWN, 0),
        unknown=counts.get(Identity.UNKNOWN, 0),
        not_on_disk=not_on_disk,
        unaccounted=sum(listed.unaccounted for listed in answer.lists),
    )
    _log.info(
        "The media server knows %d videos, does not know %d, and lists %d that are not on the disk",
        *(result.known, result.unknown, result.not_on_disk),
    )
    return result


def is_about(title_id: int) -> ColumnElement[bool]:
    """Events of a title and of the files it has now."""
    files = select(MediaFileTitle.media_file_id).where(MediaFileTitle.title_id == title_id)
    return or_(Event.title_id == title_id, Event.media_file_id.in_(files))


def server_prefix(server_id: str) -> str:
    """Begins the keys of this server's own references, which another server may use for something else."""
    return f"server:{server_id}:"


def _refuse_another(db: Session, server_id: str) -> None:
    connected = select(MediaServerRow.id).where(MediaServerRow.server_id == server_id)
    if db.scalar(connected.limit(1)) is None:
        raise another_server()


@dataclass(frozen=True)
class _List:
    library: Library
    titles: list[Title]
    entries: list[Entry]
    unaccounted: int


@dataclass
class _Answer:
    lists: list[_List] = field(default_factory=list)
    problem: ServerError | None = None


def _confirm(server: MediaServer, id: str, answer: _Answer) -> None:
    """Raises ServerError when it is not certain that `answer` came from the server with this id."""
    try:
        must_be(server, id)
    except ServerError as error:
        if error.code == "another_server":
            raise
        raise answer.problem or error from None


def _note_gone(sessions: sessionmaker[Session], server_id: str, there: set[str]) -> None:
    gone = Root.library_id.not_in(there)
    changed = Root.library_gone != gone
    with sessions() as db:
        # Without the look, every reading would wait for its turn to write.
        if db.scalar(select(Root.id).where(changed).limit(1)):
            lock_writes(db)
            _refuse_another(db, server_id)
            db.execute(update(Root).where(changed).values(library_gone=gone))
            db.commit()


def _read(server: MediaServer, libraries: Iterable[Library], stop: Callable[[], bool]) -> _Answer:
    answer = _Answer()
    for library in libraries:
        if stop():
            break
        try:
            titles, entries = list(server.titles(library)), list(server.entries(library))
        except ServerError as error:
            answer.problem = answer.problem or error
            if error.code != "bad_answer":
                break
            continue
        if titles and entries:
            answer.lists.append(_List(library, titles, entries, server.unaccounted(library)))
    return answer


@dataclass(frozen=True)
class _Place:
    """What a file's root and the server's list of it say about the file."""

    first: bool
    waits: bool
    """The server did not list all it has, so a file missing from the list may still be known to it."""


def _store(sessions: sessionmaker[Session], server_id: str, answer: _Answer, stop: Callable[[], bool]) -> int:
    """Gives how many of the server's files are not on the disk."""
    with sessions() as db:
        # Before anything is read, so that nothing changes between comparing and writing.
        db.execute(text("BEGIN IMMEDIATE"))
        # The owner may have connected another one while this one was read.
        _refuse_another(db, server_id)
        change = _Update(db, server_prefix(server_id), answer)
        if change.store(stop):
            db.commit()
    return change.not_on_disk


class _Update:
    def __init__(self, db: Session, prefix: str, answer: _Answer) -> None:
        self._db = db
        self._roots: set[int] = set()
        """Those that were compared."""
        self._places: dict[int, _Place] = {}
        """By file."""
        self._wanted: dict[int, set[tuple[Offer, Spot | None]]] = {}
        """By file, empty for those the server does not know."""
        self._doubtful: set[int] = set()
        """Files of which the server also names a title it did not list."""
        self._episodes: dict[tuple[int, Spot], int] = {}
        self._subtitles: dict[int, dict[str, ServerSubtitle]] = {}
        """Those that only the server may have, by file and `ref`."""
        self._joined: dict[int, set[int]] = {}
        """The titles that each file was not at before."""
        self.not_on_disk = 0

        offers: dict[str, Offer] = {}
        for listed in answer.lists:
            for title in listed.titles:
                ids = {name: id for name, id in title.ids.items() if id}
                offer = Offer(prefix + title.ref, MediaKind(listed.library.kind), title, ids)
                offers.setdefault(title.ref, offer)
        for listed in answer.lists:
            self._compare(listed, offers)
        read = {listed.library.id for listed in answer.lists}
        # Otherwise a title in none of the lists may still be on the server.
        certain = read >= set(db.scalars(select(Root.library_id))) and not any(
            listed.unaccounted for listed in answer.lists
        )
        known = _known_titles(db)
        self._groups = [
            group
            for kind in MediaKind
            for group in resolve(
                [offer for offer in offers.values() if offer.kind is kind],
                [title for title in known if title.kind is kind],
                certain=certain,
                prefix=prefix,
            )
        ]

    def store(self, stop: Callable[[], bool]) -> bool:
        """Gives whether it came to the end."""
        for groups in batched(self._groups, _TITLES_AT_ONCE, strict=False):
            if stop():
                return False
            self._store_titles(groups)
        for files in batched(sorted(self._wanted), _ROWS_AT_ONCE, strict=False):
            if stop():
                return False
            self._store_files(files)
        self._pick_profiles()
        for files in batched(sorted(self._subtitles), _ROWS_AT_ONCE, strict=False):
            store_listed(self._db, {id: self._subtitles[id] for id in files})
        # Until a scan has seen the whole folder, most of it is still to be identified for the first time.
        scanned = Root.last_complete_scan.is_not(None)
        read = Root.id.in_(self._roots)
        self._db.execute(update(Root).where(read, scanned).values(last_read=datetime.now(UTC)))
        return not stop()

    def _compare(self, listed: _List, offers: Mapping[str, Offer]) -> None:
        by_file: defaultdict[str, list[Entry]] = defaultdict(list)
        for entry in listed.entries:
            by_file[entry.file].append(entry)
        below_a_root: set[str] = set()
        found: set[str] = set()
        for root in self._db.scalars(select(Root).where(Root.library_id == listed.library.id)):
            paths = {
                os.fsencode(path): file for file in by_file if (path := to_relative(root.server_folder, file))
            }
            if not paths:
                continue
            self._roots.add(root.id)
            place = _Place(root.last_read is None, listed.unaccounted > 0)
            present = select(MediaFile.raw_path, MediaFile.id).where(
                MediaFile.root_id == root.id, MediaFile.missing_since.is_(None)
            )
            files = dict(self._db.execute(present).all())
            same = _match(paths, files)
            for raw_path, id in files.items():
                self._wanted[id] = set()
                self._places[id] = place
                if raw_path in same or not place.waits:
                    self._subtitles[id] = {}
                if raw_path in same:
                    file = paths[same[raw_path]]
                    found.add(file)
                    for entry in by_file[file]:
                        self._subtitles[id] |= {each.ref: each for each in entry.subtitles}
                        if offer := offers.get(entry.title_ref):
                            spot = _spot(entry)
                            self._wanted[id].add((offer, spot))
                            offer.files.add(id)
                            if spot:
                                offer.present.add(spot)
                        else:
                            self._doubtful.add(id)
            rules = Rules(root.exclusions)
            is_movies = root.media_type is MediaKind.MOVIE
            left_out = extras_beside_films(paths, files) if is_movies else set()
            below_a_root |= {paths[path] for path in paths.keys() - left_out if is_looked_for(path, rules)}
        self.not_on_disk += len(below_a_root - found)
        for entry in listed.entries:
            if (offer := offers.get(entry.title_ref)) and (spot := _spot(entry)):
                offer.episodes.setdefault(spot, set()).update(filter(None, [entry.episode_name]))

    def _store_titles(self, groups: Sequence[Group]) -> None:
        db = self._db
        # First, so that the history names the film as it was.
        self._release_files({group.homes[0].id for group in groups if group.corrected})
        ids = [group.homes[0].id for group in groups if group.homes]
        titles = {title.id: title for title in db.scalars(select(MediaTitle).where(MediaTitle.id.in_(ids)))}
        stored: list[tuple[Group, MediaTitle]] = []
        for group in groups:
            if group.homes:
                title = titles[group.homes[0].id]
                before = _facts(title)
                _describe(title, group)
                if event := _change(before, _facts(title)):
                    kind, reason, detail = event
                    db.add(_event(kind, reason, detail, title_id=title.id))
            else:
                title = MediaTitle(kind=group.offers[0].kind)
                _describe(title, group)
                db.add(title)
            stored.append((group, title))
        db.flush()
        for group, title in stored:
            group.title_id = title.id
        _store_keys(db, groups)
        self._store_episodes(groups)

    def _release_files(self, titles: set[int]) -> None:
        """Files the server does not list lose these titles, also those that are missing now.

        Of a root that was not compared, nobody knows what the server lists."""
        for some in batched(titles, _ROWS_AT_ONCE, strict=False):
            linked = select(MediaFileTitle.media_file_id).where(MediaFileTitle.title_id.in_(some))
            files = self._db.execute(
                select(MediaFile.id, MediaFile.path).where(
                    MediaFile.id.in_(linked), MediaFile.root_id.in_(self._roots)
                )
            ).all()
            unlisted = [
                (id, path) for id, path in files if not self._wanted.get(id) and id not in self._doubtful
            ]
            for rows in batched(unlisted, _ROWS_AT_ONCE, strict=False):
                links = _links(self._db, [id for id, _ in rows])
                news = []
                for id, path in rows:
                    before = set(links[id])
                    news.append((id, path, before, {link for link in before if link[0] not in titles}))
                self._change_links(news, links)
                _record(self._db, news, corrected=True)

    def _change_links(self, news: Sequence[_News], links: Mapping[int, Mapping[_Link, int]]) -> None:
        """`links` has the row of each link there is now."""
        removed = [links[id][link] for id, _, before, after in news for link in before - after]
        added = [
            {"media_file_id": id, "title_id": title, "episode_id": episode}
            for id, _, before, after in news
            for title, episode in _sorted(after - before)
        ]
        changes = [
            {"id": id, "identity": Identity.KNOWN if after else Identity.UNKNOWN, "coverage_stale": True}
            for id, _, _, after in news
        ]
        for rows in batched(removed, _ROWS_AT_ONCE, strict=False):
            self._db.execute(delete(MediaFileTitle).where(MediaFileTitle.id.in_(rows)))
        if added:
            self._db.execute(insert(MediaFileTitle), added)
        if changes:
            self._db.execute(update(MediaFile), changes)

    def _store_episodes(self, groups: Sequence[Group]) -> None:
        db = self._db
        ids = [group.title_id for group in groups]
        rows = db.scalars(select(Episode).where(Episode.title_id.in_(ids)))
        stored = {(row.title_id, (row.season, row.number)): row for row in rows}
        for group in groups:
            if group.title_id is None:
                continue
            present = set().union(*(offer.present for offer in group.offers))
            for spot, name in _episode_names(group).items():
                episode = stored.get((group.title_id, spot))
                if episode is None:
                    if spot in present:
                        episode = Episode(title_id=group.title_id, season=spot[0], number=spot[1], name=name)
                        stored[group.title_id, spot] = episode
                        db.add(episode)
                elif name and (group.source or not episode.name):
                    episode.name = name
        db.flush()
        self._episodes |= {place: episode.id for place, episode in stored.items()}

    def _store_files(self, ids: Sequence[int]) -> None:
        columns = select(MediaFile.id, MediaFile.path, MediaFile.identity)
        links = _links(self._db, ids)
        news: list[_News] = []
        nameless: list[int] = []
        for id, path, identity in self._db.execute(columns.where(MediaFile.id.in_(ids))):
            before, after, place = set(links.get(id, ())), self._links_wanted(id), self._places[id]
            if not after or ((place.waits or id in self._doubtful) and after < before):
                after = before
            if after != before:
                news.append((id, path, before, after))
                if joined := {title for title, _ in after} - {title for title, _ in before}:
                    self._joined[id] = joined
            elif not after and not place.waits and identity is not Identity.UNKNOWN:
                nameless.append(id)
        self._change_links(news, links)
        if nameless:
            unknown = update(MediaFile).where(MediaFile.id.in_(nameless))
            self._db.execute(unknown.values(identity=Identity.UNKNOWN))
        _record(self._db, [new for new in news if new[2] or not self._places[new[0]].first])

    def _pick_profiles(self) -> None:
        """A file without a profile gets the one of most files in the titles it joins, also missing ones.

        No profile counts too, but a tie goes to a profile. Files that join now are not counted."""
        linked = select(MediaFileTitle.title_id, MediaFile.id, MediaFile.pinned_profile_id).join(
            MediaFile, MediaFile.id == MediaFileTitle.media_file_id
        )
        others: defaultdict[int, dict[int, int | None]] = defaultdict(dict)
        """The profile of each, by title."""
        undecided: defaultdict[frozenset[int], set[int]] = defaultdict(set)
        for titles in batched(set().union(*self._joined.values()), _ROWS_AT_ONCE, strict=False):
            for title, file, profile in self._db.execute(linked.where(MediaFileTitle.title_id.in_(titles))):
                joined = self._joined.get(file, set())
                if title not in joined:
                    others[title][file] = profile
                elif profile is None:
                    undecided[frozenset(joined)].add(file)
        changes = []
        for joined_now, files in undecided.items():
            count = Counter({file: id for title in joined_now for file, id in others[title].items()}.values())
            most = max(
                count,
                key=lambda profile: (count[profile], profile is not None, -(profile or 0)),
                default=None,
            )
            if most:
                changes += [{"id": file, "pinned_profile_id": most} for file in files]
        if changes:
            self._db.execute(update(MediaFile), changes)

    def _links_wanted(self, file: int) -> set[_Link]:
        links: set[_Link] = set()
        for offer, spot in self._wanted[file]:
            title = offer.group and offer.group.title_id
            if title:
                links.add((title, self._episodes[title, spot] if spot else None))
        return links


type _Link = tuple[int, int | None]
"""A title and perhaps an episode of it."""
type _News = tuple[int, str, set[_Link], set[_Link]]
"""A file, its path, and its links before and after."""


def _spot(entry: Entry) -> Spot | None:
    return None if entry.season is None or entry.episode is None else (entry.season, entry.episode)


def _match(listed: Iterable[bytes], files: Iterable[bytes]) -> dict[bytes, bytes]:
    """The listed path for each file. Two that differ only in their Unicode form are not told apart."""
    listed, files = set(listed), set(files)
    same = {path: path for path in listed & files}
    others = _by_form(listed - files)
    for form, paths in _by_form(files - listed).items():
        if len(paths) == 1 and len(others.get(form, ())) == 1:
            same[paths[0]] = others[form][0]
    return same


def _by_form(paths: Iterable[bytes]) -> dict[str, list[bytes]]:
    found: defaultdict[str, list[bytes]] = defaultdict(list)
    for path in paths:
        found[form_of_path(path)].append(path)
    return found


def form_of_path(raw_path: bytes) -> str:
    """The same for a name in each of its Unicode forms."""
    return unicodedata.normalize("NFC", os.fsdecode(raw_path))


def is_looked_for(raw_path: bytes, rules: Rules) -> bool:
    extension = os.fsdecode(raw_path).rpartition(".")[2].lower()
    return extension in VIDEOS and not rules.skip_file(tuple(raw_path.split(b"/")))


def _known_titles(db: Session) -> list[Known]:
    titles: dict[int, Known] = {}
    for row in db.execute(
        select(
            *(MediaTitle.id, MediaTitle.kind, MediaTitle.name, MediaTitle.source),
            *(getattr(MediaTitle, f"{name}_id") for name in ID_FORMS),
        ).order_by(MediaTitle.id)
    ):
        ids = {name: getattr(row, f"{name}_id") for name in ID_FORMS}
        titles[row.id] = Known(
            id=row.id,
            kind=row.kind,
            name=row.name,
            source=row.source,
            ids={name: id for name, id in ids.items() if id},
        )
    for key, title in db.execute(select(TitleKey.key, TitleKey.title_id)):
        titles[title].refs.add(key)
    present = select(MediaFileTitle.title_id, MediaFileTitle.media_file_id).join(
        MediaFile, MediaFile.id == MediaFileTitle.media_file_id
    )
    for title, file in db.execute(present.where(MediaFile.missing_since.is_(None))):
        titles[title].files.add(file)
    return list(titles.values())


def _facts(title: MediaTitle) -> dict[str, Any]:
    return {name: getattr(title, name) for name in ("name", "year", *(f"{name}_id" for name in ID_FORMS))}


def _describe(title: MediaTitle, group: Group) -> None:
    for name in ID_FORMS:
        setattr(title, f"{name}_id", group.ids.get(name))
    if group.source is None:
        return
    given = group.source.title
    # A server can lose a name while it reads its files again.
    title.name = given.name or title.name or ""
    title.search_name = title.sort_name = fold(title.name)
    title.year, title.summary = given.year, given.summary
    title.source, title.source_version = group.source.key, given.version
    title.poster_ref, title.background_ref = given.poster, given.background


def _change(before: dict[str, Any], after: dict[str, Any]) -> tuple[EventKind, str, dict[str, Any]] | None:
    corrected = any(before[name] and before[name] != after[name] for name in before if name.endswith("_id"))
    if not corrected and all(before[name] == after[name] for name in ("name", "year")):
        return None
    shown = after if corrected else ("name", "year")
    detail = {
        "type": "title",
        "from": {name: before[name] for name in shown},
        "to": {name: after[name] for name in shown},
    }
    if corrected:
        return EventKind.CORRECTED, "ids_changed", detail
    return EventKind.RENAMED, "name_changed", detail


def _event(kind: EventKind, reason: str, detail: dict[str, Any], **about: int | None) -> Event:
    return Event(at=datetime.now(UTC), kind=kind, actor=Actor.SERVER, reason=reason, detail=detail, **about)


def _store_keys(db: Session, groups: Sequence[Group]) -> None:
    wanted = {(group.offers[0].kind, key): group.title_id for group in groups for key in group.keys}
    columns = select(TitleKey.id, TitleKey.kind, TitleKey.key, TitleKey.title_id)
    old: list[int] = []
    for keys in batched({key for _, key in wanted}, _ROWS_AT_ONCE, strict=False):
        for id, kind, key, title in db.execute(columns.where(TitleKey.key.in_(keys))).all():
            if wanted.get((kind, key)) == title:
                del wanted[kind, key]
            elif (kind, key) in wanted:
                old.append(id)
    for rows in batched(old, _ROWS_AT_ONCE, strict=False):
        db.execute(delete(TitleKey).where(TitleKey.id.in_(rows)))
    if wanted:
        new = [{"kind": kind, "key": key, "title_id": title} for (kind, key), title in wanted.items()]
        db.execute(insert(TitleKey), new)


def _episode_names(group: Group) -> dict[Spot, str | None]:
    """The title that gives the description also gives the names, and others only what it lacks."""
    names: dict[Spot, str | None] = {}
    for offer in sorted(group.offers, key=lambda offer: (offer is not group.source, offer.rank)):
        for spot, given in offer.episodes.items():
            names[spot] = names.get(spot) or min(given, default=None)
    return names


def _links(db: Session, files: Sequence[int]) -> dict[int, dict[_Link, int]]:
    found: defaultdict[int, dict[_Link, int]] = defaultdict(dict)
    for row in db.scalars(select(MediaFileTitle).where(MediaFileTitle.media_file_id.in_(files))):
        found[row.media_file_id][row.title_id, row.episode_id] = row.id
    return found


def _sorted(links: Iterable[_Link]) -> list[_Link]:
    return sorted(links, key=lambda link: (link[0], link[1] or 0))


def _record(db: Session, news: Sequence[_News], *, corrected: bool = False) -> None:
    links = {link for _, _, before, after in news for link in before | after}
    titles: dict[int, str] = {}
    episodes: dict[int, Spot] = {}
    for ids in batched({title for title, _ in links}, _ROWS_AT_ONCE, strict=False):
        names = db.execute(select(MediaTitle.id, MediaTitle.name).where(MediaTitle.id.in_(ids)))
        titles |= dict(names.all())
    for ids in batched({episode for _, episode in links if episode}, _ROWS_AT_ONCE, strict=False):
        rows = db.execute(select(Episode.id, Episode.season, Episode.number).where(Episode.id.in_(ids)))
        episodes |= {id: (season, number) for id, season, number in rows}

    def shown(links: set[_Link]) -> list[dict[str, Any]]:
        found = []
        for title, episode in _sorted(links):
            season, number = episodes[episode] if episode else (None, None)
            found.append({"title": titles[title], "season": season, "episode": number})
        return found

    for file, path, before, after in news:
        title, episode = _sorted(before - after if corrected else after)[0]
        detail: dict[str, Any] = {"type": "video", "path": path, "to": shown(after)}
        if before:
            detail["from"] = shown(before)
        if corrected:
            kind, reason = EventKind.MOVED if after else EventKind.UNIDENTIFIED, "title_corrected"
        elif not before:
            kind, reason = EventKind.IDENTIFIED, "found_on_server"
        else:
            same = {title for title, _ in before} == {title for title, _ in after}
            kind, reason = EventKind.MOVED, "episode_changed" if same else "title_changed"
        db.add(_event(kind, reason, detail, title_id=title, episode_id=episode, media_file_id=file))
