import logging
import os
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import batched
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.dialects.sqlite import insert as upsert
from sqlalchemy.orm import Session, sessionmaker

from submon.db.models import (
    Actor,
    Episode,
    Event,
    Identity,
    MediaFile,
    MediaFileTitle,
    MediaKind,
    MediaTitle,
    Root,
    TitleKey,
)
from submon.library.folders import to_relative
from submon.library.walk import VIDEOS, Rules
from submon.names.fold import fold
from submon.servers.base import Entry, Library, MediaServer, ServerError, Title

_log = logging.getLogger(__name__)

_FILES_AT_ONCE = 1000
_EPISODES_AT_ONCE = 2000

type _Spot = tuple[int, int]
"""Season and episode number."""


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
    """Learns from the media server what the scanned videos are. Only one may run at a time.

    Raises ServerError when a library could not be read, after storing what the others say. What was known
    about the videos of that library stays as it was.
    """
    prefix = server_prefix(server)
    with sessions() as db:
        wanted = set(db.scalars(select(Root.library_id)))
    answer = _read(server, wanted, stop)
    not_on_disk = 0
    if answer.lists and not stop():
        change = _Update(sessions, prefix, answer)
        change.write(stop)
        not_on_disk = change.not_on_disk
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


def server_prefix(server: MediaServer) -> str:
    """Begins the keys of this server's own references, which another server may use for something else."""
    return f"server:{server.check().id}:"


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
    complete: bool = True
    """Whether every library of a root was read, so that a title in none of the lists is gone."""


def _read(server: MediaServer, wanted: set[str], stop: Callable[[], bool]) -> _Answer:
    answer = _Answer()
    for library in server.libraries():
        if library.id not in wanted:
            continue
        if stop():
            break
        try:
            titles, entries = list(server.titles(library)), list(server.entries(library))
        except ServerError as error:
            answer.problem = answer.problem or error
            answer.complete = False
            if error.code != "bad_answer":
                break
            continue
        if titles and entries:
            answer.lists.append(_List(library, titles, entries, server.unaccounted(library)))
        else:
            answer.complete = False
    return answer


@dataclass(eq=False)
class _Offer:
    """A title as the server lists it."""

    key: str
    kind: MediaKind
    title: Title
    ids: Mapping[str, str]
    files: set[int] = field(default_factory=set)
    episodes: dict[_Spot, set[str]] = field(default_factory=dict)
    """The names given to each. Only some of them may be on the disk."""
    present: set[_Spot] = field(default_factory=set)
    group: _Group | None = None

    @property
    def rank(self) -> tuple[int, str]:
        return len(self.key), self.key


@dataclass(eq=False)
class _Known:
    """A title as the database has it."""

    id: int
    kind: MediaKind
    name: str
    pinned: bool
    source: str | None
    ids: dict[str, str] = field(default_factory=dict)
    refs: set[str] = field(default_factory=set)
    files: set[int] = field(default_factory=set)


@dataclass(eq=False)
class _Group:
    """Everything that is one title."""

    ids: dict[str, str]
    offers: list[_Offer] = field(default_factory=list)
    known: list[_Known] = field(default_factory=list)
    absorbed: bool = False
    keys: set[str] = field(default_factory=set)
    title_id: int | None = None
    source: _Offer | None = None
    """Gives the name, description and pictures. None when they must stay as they are for now."""

    @property
    def files(self) -> set[int]:
        return set().union(*(offer.files for offer in self.offers))


@dataclass(frozen=True)
class _Place:
    """A root as it was when its files were compared."""

    library_id: str
    server_folder: str
    raw_path: bytes
    first: bool
    waits: bool
    """The server did not list all it has, so a file missing from the list may still be known to it."""


class _Update:
    def __init__(self, sessions: sessionmaker[Session], prefix: str, answer: _Answer) -> None:
        self._sessions = sessions
        self._prefix = prefix
        self._places: dict[int, _Place] = {}
        self._wanted: dict[int, set[tuple[_Offer, _Spot | None]]] = {}
        """By file, empty for those the server does not know."""
        self._doubtful: set[int] = set()
        """Files of which the server also names a title it did not list."""
        self._episodes: dict[tuple[int, _Spot], int] = {}
        self.not_on_disk = 0

        offers: dict[str, _Offer] = {}
        for listed in answer.lists:
            for title in listed.titles:
                ids = {name: id for name, id in title.ids.items() if id}
                offer = _Offer(prefix + title.ref, MediaKind(listed.library.kind), title, ids)
                offers.setdefault(title.ref, offer)
        with sessions() as db:
            for listed in answer.lists:
                self._compare(db, listed, offers)
            known = _known_titles(db)
        self._groups = [
            group
            for kind in MediaKind
            for group in _resolve(
                [offer for offer in offers.values() if offer.kind is kind],
                [title for title in known if title.kind is kind],
            )
        ]
        for group in self._groups:
            group.source = self._source(group, answer.complete)

    def write(self, stop: Callable[[], bool]) -> None:
        for groups in _by_size(self._groups):
            if stop():
                return
            self._store_titles(groups)
        for files in batched(sorted(self._wanted), _FILES_AT_ONCE, strict=False):
            if stop():
                return
            self._store_files(files)
        with self._sessions.begin() as db:
            read = self._lock(db)
            # Until a scan has seen the whole folder, most of it is still to be identified for the first time.
            scanned = Root.last_complete_scan.is_not(None)
            db.execute(update(Root).where(Root.id.in_(read), scanned).values(last_read=datetime.now(UTC)))

    def _compare(self, db: Session, listed: _List, offers: Mapping[str, _Offer]) -> None:
        by_file: defaultdict[str, list[Entry]] = defaultdict(list)
        for entry in listed.entries:
            by_file[entry.file].append(entry)
        below_a_root: set[str] = set()
        found: set[str] = set()
        for root in db.scalars(select(Root).where(Root.library_id == listed.library.id)):
            paths = {
                os.fsencode(path): file for file in by_file if (path := to_relative(root.server_folder, file))
            }
            if not paths:
                continue
            self._places[root.id] = _Place(
                root.library_id,
                root.server_folder,
                root.raw_path,
                root.last_read is None,
                listed.unaccounted > 0,
            )
            present = select(MediaFile.raw_path, MediaFile.id).where(
                MediaFile.root_id == root.id, MediaFile.missing_since.is_(None)
            )
            files = dict(db.execute(present).all())
            same = _match(paths, files)
            for raw_path, id in files.items():
                self._wanted[id] = set()
                if raw_path in same:
                    file = paths[same[raw_path]]
                    found.add(file)
                    for entry in by_file[file]:
                        if offer := offers.get(entry.title_ref):
                            spot = _spot(entry)
                            self._wanted[id].add((offer, spot))
                            offer.files.add(id)
                            if spot:
                                offer.present.add(spot)
                        else:
                            self._doubtful.add(id)
            rules = Rules(root.exclusions)
            below_a_root |= {file for raw_path, file in paths.items() if _is_looked_for(raw_path, rules)}
        self.not_on_disk += len(below_a_root - found)
        for entry in listed.entries:
            if (offer := offers.get(entry.title_ref)) and (spot := _spot(entry)):
                offer.episodes.setdefault(spot, set()).update(filter(None, [entry.episode_name]))

    def _source(self, group: _Group, complete: bool) -> _Offer | None:
        first = min(group.offers, key=lambda offer: offer.rank)
        current = group.known[0].source if group.known else None
        for offer in group.offers:
            if offer.key == current:
                return offer
        # Otherwise a library that cannot be read for a while would change the name back and forth.
        waits = not complete and current is not None and current.startswith(self._prefix)
        return None if waits else first

    def _lock(self, db: Session) -> list[int]:
        """Takes the write lock, and gives the compared roots that are still the same."""
        columns = (Root.id, Root.library_id, Root.server_folder, Root.raw_path)
        roots = db.execute(update(Root).values(name=Root.name).returning(*columns)).all()
        return [
            id
            for id, library_id, server_folder, raw_path in roots
            if (place := self._places.get(id))
            and (place.library_id, place.server_folder, place.raw_path)
            == (library_id, server_folder, raw_path)
        ]

    def _store_titles(self, groups: Sequence[_Group]) -> None:
        with self._sessions.begin() as db:
            self._lock(db)
            ids = [group.known[0].id for group in groups if group.known]
            titles = {
                title.id: title for title in db.scalars(select(MediaTitle).where(MediaTitle.id.in_(ids)))
            }
            stored: list[tuple[_Group, MediaTitle]] = []
            for group in groups:
                title = titles.get(group.known[0].id) if group.known else None
                before = None if title is None else _facts(title)
                if title is None:
                    title = MediaTitle(kind=group.offers[0].kind)
                    db.add(title)
                _describe(title, group)
                stored.append((group, title))
                if before and (event := _change(before, _facts(title))):
                    kind, reason, detail = event
                    db.add(_event(kind, reason, detail, title_id=title.id))
            db.flush()
            for group, title in stored:
                group.title_id = title.id
            _store_keys(db, groups)
            self._store_episodes(db, groups)

    def _store_episodes(self, db: Session, groups: Sequence[_Group]) -> None:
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
        with self._sessions.begin() as db:
            roots = self._lock(db)
            files = db.execute(
                select(MediaFile.id, MediaFile.root_id, MediaFile.path, MediaFile.identity).where(
                    MediaFile.id.in_(ids), MediaFile.root_id.in_(roots), MediaFile.missing_since.is_(None)
                )
            ).all()
            links = _links(db, [file.id for file in files])
            changes: list[dict[str, Any]] = []
            added: list[dict[str, Any]] = []
            removed: list[int] = []
            news: list[tuple[int, str, set[_Link], set[_Link]]] = []
            for id, root_id, path, identity in files:
                place = self._places[root_id]
                before, after = links.get(id, {}), self._links_wanted(id)
                if not after or ((place.waits or id in self._doubtful) and after < before.keys()):
                    after = set(before)
                now = Identity.KNOWN if after else identity if place.waits else Identity.UNKNOWN
                values: dict[str, Any] = {"identity": now} if now is not identity else {}
                if after != before.keys():
                    values["coverage_stale"] = True
                    removed += [before[link] for link in before.keys() - after]
                    new = after - before.keys()
                    added += [{"media_file_id": id, "title_id": t, "episode_id": e} for t, e in _sorted(new)]
                    if before or not place.first:
                        news.append((id, path, set(before), after))
                if values:
                    changes.append({"id": id, **values})
            for rows in batched(removed, _FILES_AT_ONCE, strict=False):
                db.execute(delete(MediaFileTitle).where(MediaFileTitle.id.in_(rows)))
            if added:
                db.execute(insert(MediaFileTitle), added)
            if changes:
                db.execute(update(MediaFile), changes)
            _record(db, news)

    def _links_wanted(self, file: int) -> set[_Link]:
        links: set[_Link] = set()
        for offer, spot in self._wanted[file]:
            title = offer.group and offer.group.title_id
            if title:
                links.add((title, self._episodes[title, spot] if spot else None))
        return links


type _Link = tuple[int, int | None]
"""A title and perhaps an episode of it."""


def _spot(entry: Entry) -> _Spot | None:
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
        found[unicodedata.normalize("NFC", os.fsdecode(path))].append(path)
    return found


def _is_looked_for(raw_path: bytes, rules: Rules) -> bool:
    extension = os.fsdecode(raw_path).rpartition(".")[2].lower()
    return extension in VIDEOS and not rules.skip_file(tuple(raw_path.split(b"/")))


def _known_titles(db: Session) -> list[_Known]:
    columns = (MediaTitle.id, MediaTitle.kind, MediaTitle.name, MediaTitle.profile_id, MediaTitle.source)
    titles = {
        id: _Known(id, kind, name, profile is not None, source)
        for id, kind, name, profile, source in db.execute(select(*columns).order_by(MediaTitle.id))
    }
    for key, title in db.execute(select(TitleKey.key, TitleKey.title_id)):
        name, _, value = key.partition(":")
        if name == "server":
            titles[title].refs.add(key)
        else:
            titles[title].ids[name] = value
    present = select(MediaFileTitle.title_id, MediaFileTitle.media_file_id).join(
        MediaFile, MediaFile.id == MediaFileTitle.media_file_id
    )
    for title, file in db.execute(present.where(MediaFile.missing_since.is_(None))):
        titles[title].files.add(file)
    return list(titles.values())


def _resolve(offers: list[_Offer], known: list[_Known]) -> list[_Group]:
    """Decides which offers are one title, and which title of the database that is.

    An id decides first, then the server's own reference, then the files. The name alone never does. Offers
    that are neither known nor on the disk are left out.
    """
    groups = _join_by_id(offers, known)
    by_ref = {ref: title for title in known for ref in title.refs}
    free = {title for group in groups if not group.offers for title in group.known}
    groups = [group for group in groups if group.offers]
    for claim in (_claim_by_ref, _claim_by_files):
        by_file = {file: title for title in reversed(known) if title in free for file in title.files}
        for group in groups:
            if not group.known and (title := claim(group, free, by_ref, by_file)):
                free.remove(title)
                group.known = [title]
                if _share_id(title.ids, group.ids):
                    group.ids = title.ids | group.ids
                group.ids = group.ids or dict(title.ids)
    groups = [group for group in groups if group.known or group.files]
    for group in groups:
        refs = {offer.key for offer in group.offers}
        group.known.sort(key=lambda title: (not title.pinned, refs.isdisjoint(title.refs), title.id))
        for offer in group.offers:
            offer.group = group
    groups.sort(key=lambda group: min(offer.rank for offer in group.offers))
    _share_out_keys(groups)
    return groups


def _join_by_id(offers: list[_Offer], known: list[_Known]) -> list[_Group]:
    """Joins what shares an id, unless another id of the same kind differs."""
    holding: defaultdict[tuple[str, str], list[_Group]] = defaultdict(list)
    groups: list[_Group] = []
    known_as = {ref: title for title in known for ref in title.refs}
    # The titles of the database come first, and the offers with most ids after them, so that the outcome
    # does not depend on the order of the server's list.
    singles = [_Group(dict(title.ids), known=[title]) for title in known]
    singles += [
        _Group(dict(offer.ids), offers=[offer])
        for offer in sorted(offers, key=lambda offer: (-len(offer.ids), offer.rank))
    ]
    for single in singles:
        near = {id(group): group for item in single.ids.items() for group in holding[item]}
        before = known_as.get(single.offers[0].key) if single.offers else None
        own = [group for group in near.values() if before in group.known]
        for group in (*own, *(group for group in near.values() if group not in own)):
            if not group.absorbed and _agree(single.ids, group.ids):
                group.absorbed = True
                single.ids |= group.ids
                single.offers = group.offers + single.offers
                single.known = group.known + single.known
        groups.append(single)
        for item in single.ids.items():
            holding[item] = [group for group in holding[item] if not group.absorbed] + [single]
    return [group for group in groups if not group.absorbed]


def _claim_by_ref(
    group: _Group, free: set[_Known], by_ref: Mapping[str, _Known], by_file: Mapping[int, _Known]
) -> _Known | None:
    """A server that lost its database counts from the beginning again, so a reference needs a second sign."""
    for offer in group.offers:
        title = by_ref.get(offer.key)
        if title in free and (
            _share_id(title.ids, group.ids)
            or not title.files.isdisjoint(offer.files)
            or (_agree(title.ids, group.ids) and fold(title.name) == fold(offer.title.name))
        ):
            return title
    return None


def _claim_by_files(
    group: _Group, free: set[_Known], by_ref: Mapping[str, _Known], by_file: Mapping[int, _Known]
) -> _Known | None:
    """For titles without ids on a new server: the same title when it would otherwise lose all its files."""
    files = group.files
    titles = {by_file[file] for file in files if file in by_file}
    if len(titles) == 1:
        [title] = titles
        if title.files <= files and not (title.ids and group.ids):
            return title
    return None


def _share_id(some: Mapping[str, str], others: Mapping[str, str]) -> bool:
    return not some.items().isdisjoint(others.items())


def _agree(some: Mapping[str, str], others: Mapping[str, str]) -> bool:
    return all(others.get(name, id) == id for name, id in some.items())


def _share_out_keys(groups: list[_Group]) -> None:
    """Two titles that differ in one id can still share another. Its key stays where it is."""
    owners: dict[str, _Group] = {}
    for group in groups:
        for key in _id_keys(group.ids):
            if key not in owners or (group.known and key in _id_keys(group.known[0].ids)):
                owners[key] = group
    for key, group in owners.items():
        group.keys.add(key)
    for group in groups:
        group.keys |= {offer.key for offer in group.offers}


def _id_keys(ids: Mapping[str, str]) -> set[str]:
    return {f"{name}:{id}" for name, id in ids.items()}


def _by_size(groups: Iterable[_Group]) -> Iterator[list[_Group]]:
    batch: list[_Group] = []
    size = 0
    for group in groups:
        batch.append(group)
        size += 1 + sum(len(offer.episodes) for offer in group.offers)
        if size >= _EPISODES_AT_ONCE:
            yield batch
            batch, size = [], 0
    if batch:
        yield batch


def _facts(title: MediaTitle) -> dict[str, Any]:
    names = ("name", "year", "imdb_id", "tmdb_id", "tvdb_id")
    return {name: getattr(title, name) for name in names}


def _describe(title: MediaTitle, group: _Group) -> None:
    for name in ("imdb", "tmdb", "tvdb"):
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


def _change(before: dict[str, Any], after: dict[str, Any]) -> tuple[str, str, dict[str, Any]] | None:
    corrected = any(before[name] and before[name] != after[name] for name in before if name.endswith("_id"))
    if not corrected and all(before[name] == after[name] for name in ("name", "year")):
        return None
    shown = after if corrected else ("name", "year")
    detail = {
        "type": "title",
        "from": {name: before[name] for name in shown},
        "to": {name: after[name] for name in shown},
    }
    return ("corrected", "ids_changed", detail) if corrected else ("renamed", "name_changed", detail)


def _event(kind: str, reason: str, detail: dict[str, Any], **about: int | None) -> Event:
    return Event(at=datetime.now(UTC), kind=kind, actor=Actor.SERVER, reason=reason, detail=detail, **about)


def _store_keys(db: Session, groups: Sequence[_Group]) -> None:
    by_title = {group.title_id: group for group in groups}
    old: list[int] = []
    right: set[str] = set()
    for row in db.execute(
        select(TitleKey.id, TitleKey.key, TitleKey.title_id).where(TitleKey.title_id.in_(by_title))
    ):
        group = by_title[row.title_id]
        if row.key in group.keys:
            right.add(row.key)
        elif not row.key.startswith("server:") and row.key not in _id_keys(group.ids):
            old.append(row.id)
    for rows in batched(old, _FILES_AT_ONCE, strict=False):
        db.execute(delete(TitleKey).where(TitleKey.id.in_(rows)))
    new = [
        {"kind": group.offers[0].kind, "key": key, "title_id": group.title_id}
        for group in groups
        for key in sorted(group.keys - right)
    ]
    if new:
        statement = upsert(TitleKey)
        moved = {"title_id": statement.excluded.title_id}
        db.execute(statement.on_conflict_do_update(index_elements=["kind", "key"], set_=moved), new)


def _episode_names(group: _Group) -> dict[_Spot, str | None]:
    """The title that gives the description also gives the names, and others only what it lacks."""
    names: dict[_Spot, str | None] = {}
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


def _record(db: Session, news: Sequence[tuple[int, str, set[_Link], set[_Link]]]) -> None:
    links = {link for _, _, before, after in news for link in before | after}
    titles: dict[int, str] = {}
    episodes: dict[int, _Spot] = {}
    for ids in batched({title for title, _ in links}, _FILES_AT_ONCE, strict=False):
        names = db.execute(select(MediaTitle.id, MediaTitle.name).where(MediaTitle.id.in_(ids)))
        titles |= dict(names.all())
    for ids in batched({episode for _, episode in links if episode}, _FILES_AT_ONCE, strict=False):
        rows = db.execute(select(Episode.id, Episode.season, Episode.number).where(Episode.id.in_(ids)))
        episodes |= {id: (season, number) for id, season, number in rows}

    def shown(links: set[_Link]) -> list[dict[str, Any]]:
        found = []
        for title, episode in _sorted(links):
            season, number = episodes[episode] if episode else (None, None)
            found.append({"title": titles[title], "season": season, "episode": number})
        return found

    for file, path, before, after in news:
        title, episode = _sorted(after)[0]
        detail: dict[str, Any] = {"type": "video", "path": path, "to": shown(after)}
        if not before:
            kind, reason = "identified", "found_on_server"
        else:
            detail["from"] = shown(before)
            same = {title for title, _ in before} == {title for title, _ in after}
            kind, reason = "moved", "episode_changed" if same else "title_changed"
        db.add(_event(kind, reason, detail, title_id=title, episode_id=episode, media_file_id=file))
