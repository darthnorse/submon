import logging
import os
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from itertools import batched
from typing import Any

from sqlalchemy import ColumnElement, Row, delete, func, insert, select, update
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
    Profile,
    Root,
    Setting,
    TitleKey,
)
from submon.library.folders import to_relative
from submon.library.identity import Group, Known, Offer, Spot, id_keys, resolve
from submon.library.walk import VIDEOS, Rules
from submon.names.fold import fold
from submon.servers.base import Entry, Library, MediaServer, ServerError, Title

_log = logging.getLogger(__name__)

_FILES_AT_ONCE = 1000
_EPISODES_AT_ONCE = 2000
_WRITES = "catalog_writes"
"""Counts what readings wrote, so that one of them notices another."""
_CHANGES = select(func.total_changes())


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
    about the videos of that library stays as it was. When another reading, perhaps of another process,
    writes meanwhile, this one compares again with what that left.
    """
    prefix = server_prefix(server)
    with sessions() as db:
        wanted = set(db.scalars(select(Root.library_id)))
    answer = _read(server, wanted, stop)
    not_on_disk = 0
    if answer.lists and not stop():
        not_on_disk = _store(sessions, prefix, answer, stop)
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
    """Events of a title and of those merged into it."""
    family = select(MediaTitle.id).where(MediaTitle.id == title_id).cte(recursive=True)
    family = family.union(select(MediaTitle.id).where(MediaTitle.merged_into == family.c.id))
    return Event.title_id.in_(select(family.c.id))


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
    """Whether every library of a root was read."""

    @property
    def certain(self) -> bool:
        """Whether a title in none of the lists is gone."""
        return self.complete and not any(listed.unaccounted for listed in self.lists)


def _read(server: MediaServer, wanted: set[str], stop: Callable[[], bool]) -> _Answer:
    libraries = server.libraries()
    # One that is not on this server any more says nothing about its videos either.
    answer = _Answer(complete=wanted <= {library.id for library in libraries})
    for library in libraries:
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


@dataclass(frozen=True)
class _Place:
    """A root as it was when its files were compared."""

    library_id: str
    server_folder: str
    raw_path: bytes
    first: bool
    waits: bool
    """The server did not list all it has, so a file missing from the list may still be known to it."""


class _Overtaken(Exception):
    """Another reading, or the owner, changed something since this one compared."""


def _store(sessions: sessionmaker[Session], prefix: str, answer: _Answer, stop: Callable[[], bool]) -> int:
    """Gives how many of the server's files are not on the disk."""
    try:
        with sessions() as db:
            change = _Update(db, prefix, answer)
        for step in change.steps():
            if stop():
                break
            with sessions.begin() as db:
                step(db)
    except _Overtaken:
        # Two that keep overtaking each other would never end, so now nobody else may write.
        with sessions.begin() as db:
            _lock(db)
            change = _Update(db, prefix, answer)
            for step in change.steps():
                if stop():
                    break
                step(db)
    return change.not_on_disk


class _Update:
    def __init__(self, db: Session, prefix: str, answer: _Answer) -> None:
        # Before everything else, so that whatever is written from now on is noticed.
        self._writes = _count_writes(db)
        self._places: dict[int, _Place] = {}
        self._wanted: dict[int, set[tuple[Offer, Spot | None]]] = {}
        """By file, empty for those the server does not know."""
        self._doubtful: set[int] = set()
        """Files of which the server also names a title it did not list."""
        self._episodes: dict[tuple[int, Spot], int] = {}
        self.not_on_disk = 0

        offers: dict[str, Offer] = {}
        for listed in answer.lists:
            for title in listed.titles:
                ids = {name: id for name, id in title.ids.items() if id}
                offer = Offer(prefix + title.ref, MediaKind(listed.library.kind), title, ids)
                offers.setdefault(title.ref, offer)
        for listed in answer.lists:
            self._compare(db, listed, offers)
        known = _known_titles(db)
        self._groups = [
            group
            for kind in MediaKind
            for group in resolve(
                [offer for offer in offers.values() if offer.kind is kind],
                [title for title in known if title.kind is kind],
                certain=answer.certain,
                prefix=prefix,
            )
        ]

    def steps(self) -> Iterator[Callable[[Session], None]]:
        """Each is for a transaction of its own, so that a scan can write in between."""
        for groups in _by_size(self._groups):
            yield partial(self._write, partial(self._store_titles, groups))
        for files in batched(sorted(self._wanted), _FILES_AT_ONCE, strict=False):
            yield partial(self._write, partial(self._store_files, files))
        yield self._finish

    def _write(self, store: Callable[[Session, list[int]], None], db: Session) -> None:
        roots = self._same_roots(db)
        if _count_writes(db) != self._writes:
            raise _Overtaken
        before = db.scalar(_CHANGES)
        store(db, roots)
        db.flush()
        if db.scalar(_CHANGES) != before:
            self._writes += 1
            row = {"name": _WRITES, "value": self._writes}
            new = upsert(Setting).values(row)
            db.execute(new.on_conflict_do_update(index_elements=["name"], set_={"value": self._writes}))

    def _finish(self, db: Session) -> None:
        # Until a scan has seen the whole folder, most of it is still to be identified for the first time.
        scanned = Root.last_complete_scan.is_not(None)
        read = Root.id.in_(self._same_roots(db))
        db.execute(update(Root).where(read, scanned).values(last_read=datetime.now(UTC)))

    def _same_roots(self, db: Session) -> list[int]:
        """The compared roots that are still the same. Takes the write lock."""
        return [
            id
            for id, library_id, server_folder, raw_path in _lock(db)
            if (place := self._places.get(id))
            and (place.library_id, place.server_folder, place.raw_path)
            == (library_id, server_folder, raw_path)
        ]

    def _compare(self, db: Session, listed: _List, offers: Mapping[str, Offer]) -> None:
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

    def _store_titles(self, groups: Sequence[Group], db: Session, roots: list[int]) -> None:
        # First, so that the history names the film as it was.
        self._release_files({title.id for group in groups for title in group.corrected}, db, roots)
        ids = [title.id for group in groups for title in group.homes]
        titles: dict[int, MediaTitle] = {}
        for some in batched(ids, _FILES_AT_ONCE, strict=False):
            rows = db.scalars(select(MediaTitle).where(MediaTitle.id.in_(some)))
            titles |= {title.id: title for title in rows}
        stored: list[tuple[Group, MediaTitle]] = []
        for group in groups:
            if group.homes:
                title = titles[group.homes[0].id]
                # The pins decided which of them stays.
                if len(group.homes) > 1 and any(
                    titles[home.id].profile_id != home.pin for home in group.homes
                ):
                    raise _Overtaken
                before = _facts(title)
                _part(db, title)
                for other in group.merged:
                    _merge(db, title, titles[other.id])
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
        self._store_episodes(db, groups)

    def _release_files(self, titles: set[int], db: Session, roots: list[int]) -> None:
        """Files the server does not list lose these titles, also those that are missing now.

        Of a root that was not compared, nobody knows what the server lists."""
        files: set[int] = set()
        for some in batched(titles, _FILES_AT_ONCE, strict=False):
            files |= set(
                db.scalars(select(MediaFileTitle.media_file_id).where(MediaFileTitle.title_id.in_(some)))
            )
        unlisted = sorted(id for id in files if not self._wanted.get(id) and id not in self._doubtful)
        for ids in batched(unlisted, _FILES_AT_ONCE, strict=False):
            links = _links(db, ids)
            news: list[_News] = []
            files_of_roots = select(MediaFile.id, MediaFile.path).where(
                MediaFile.id.in_(ids), MediaFile.root_id.in_(roots)
            )
            for id, path in db.execute(files_of_roots):
                before = set(links[id])
                news.append((id, path, before, {link for link in before if link[0] not in titles}))
            for id, _, before, after in news:
                rows = [links[id][link] for link in before - after]
                db.execute(delete(MediaFileTitle).where(MediaFileTitle.id.in_(rows)))
            changes = [
                {"id": id, "identity": Identity.KNOWN if after else Identity.UNKNOWN, "coverage_stale": True}
                for id, _, _, after in news
            ]
            if changes:
                db.execute(update(MediaFile), changes)
            _record(db, news, corrected=True)

    def _store_episodes(self, db: Session, groups: Sequence[Group]) -> None:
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

    def _store_files(self, ids: Sequence[int], db: Session, roots: list[int]) -> None:
        files = db.execute(
            select(MediaFile.id, MediaFile.root_id, MediaFile.path, MediaFile.identity).where(
                MediaFile.id.in_(ids), MediaFile.root_id.in_(roots), MediaFile.missing_since.is_(None)
            )
        ).all()
        links = _links(db, [file.id for file in files])
        changes: list[dict[str, Any]] = []
        added: list[dict[str, Any]] = []
        removed: list[int] = []
        news: list[_News] = []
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
        found[unicodedata.normalize("NFC", os.fsdecode(path))].append(path)
    return found


def _is_looked_for(raw_path: bytes, rules: Rules) -> bool:
    extension = os.fsdecode(raw_path).rpartition(".")[2].lower()
    return extension in VIDEOS and not rules.skip_file(tuple(raw_path.split(b"/")))


def _lock(db: Session) -> Sequence[Row[int, str, str, bytes]]:
    """Takes the write lock, and gives the roots."""
    columns = (Root.id, Root.library_id, Root.server_folder, Root.raw_path)
    return db.execute(update(Root).values(name=Root.name).returning(*columns)).all()


def _count_writes(db: Session) -> int:
    return db.scalar(select(Setting.value).where(Setting.name == _WRITES)) or 0


def _known_titles(db: Session) -> list[Known]:
    titles: dict[int, Known] = {}
    parents: dict[int, int] = {}
    for row in db.execute(
        select(
            *(MediaTitle.id, MediaTitle.kind, MediaTitle.name, MediaTitle.source, MediaTitle.merged_into),
            *(MediaTitle.profile_id, MediaTitle.pin_before_merge),
            *(MediaTitle.imdb_id, MediaTitle.tmdb_id, MediaTitle.tvdb_id),
        ).order_by(MediaTitle.id)
    ):
        ids = {"imdb": row.imdb_id, "tmdb": row.tmdb_id, "tvdb": row.tvdb_id}
        titles[row.id] = Known(
            id=row.id,
            kind=row.kind,
            name=row.name,
            pin=row.profile_id,
            pin_before_merge=row.pin_before_merge,
            source=row.source,
            ids={name: id for name, id in ids.items() if id},
        )
        if row.merged_into:
            parents[row.id] = row.merged_into
    for child, parent in parents.items():
        titles[child].parent = titles[parent]
    for key, title in db.execute(select(TitleKey.key, TitleKey.title_id)):
        if key.startswith("server:"):
            titles[title].refs.add(key)
    present = select(MediaFileTitle.title_id, MediaFileTitle.media_file_id).join(
        MediaFile, MediaFile.id == MediaFileTitle.media_file_id
    )
    for title, file in db.execute(present.where(MediaFile.missing_since.is_(None))):
        titles[title].files.add(file)
    return list(titles.values())


def _by_size(groups: Iterable[Group]) -> Iterator[list[Group]]:
    batch: list[Group] = []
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


def _describe(title: MediaTitle, group: Group) -> None:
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


def _part(db: Session, title: MediaTitle) -> None:
    """A title that was merged into another one is on its own again, with the pin it had."""
    if title.merged_into is None:
        return
    detail = {"type": "title", "name": title.name, "from": db.get_one(MediaTitle, title.merged_into).name}
    title.merged_into = None
    title.profile_id = title.profile_id or title.pin_before_merge
    title.pin_before_merge = None
    db.add(_event("separated", "ids_changed", detail, title_id=title.id))


def _merge(db: Session, title: MediaTitle, other: MediaTitle) -> None:
    """The other one keeps its row, ids and references, because the server may have given a wrong id."""
    pin = other.profile_id or other.pin_before_merge
    detail = {
        "type": "title",
        "kept": {"name": title.name, "profile": _profile_name(db, title.profile_id)},
        "merged": {"name": other.name, "profile": _profile_name(db, pin)},
    }
    other.merged_into, other.pin_before_merge, other.profile_id = title.id, pin, None
    differ = pin and title.profile_id != pin
    db.add(_event("merged", "pins_differed" if differ else "shared_id", detail, title_id=title.id))


def _profile_name(db: Session, profile_id: int | None) -> str | None:
    return db.get_one(Profile, profile_id).name if profile_id else None


def _store_keys(db: Session, groups: Sequence[Group]) -> None:
    wanted = {
        (group.offers[0].kind, key): home.id if home else group.title_id
        for group in groups
        for key, home in group.keys.items()
    }
    ids = {group.title_id: id_keys(group.ids) for group in groups}
    columns = select(TitleKey.id, TitleKey.kind, TitleKey.key, TitleKey.title_id)
    found = list(db.execute(columns.where(TitleKey.title_id.in_(ids))))
    for keys in batched({key for _, key in wanted}, _FILES_AT_ONCE, strict=False):
        found += db.execute(columns.where(TitleKey.key.in_(keys)))
    old: set[int] = set()
    for id, kind, key, title in found:
        if (kind, key) in wanted:
            if wanted[kind, key] == title:
                del wanted[kind, key]
            else:
                old.add(id)
        elif title in ids and not key.startswith("server:") and key not in ids[title]:
            old.add(id)
    for rows in batched(old, _FILES_AT_ONCE, strict=False):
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
        title, episode = _sorted(before - after if corrected else after)[0]
        detail: dict[str, Any] = {"type": "video", "path": path, "to": shown(after)}
        if before:
            detail["from"] = shown(before)
        if corrected:
            kind, reason = "moved" if after else "unidentified", "title_corrected"
        elif not before:
            kind, reason = "identified", "found_on_server"
        else:
            same = {title for title, _ in before} == {title for title, _ in after}
            kind, reason = "moved", "episode_changed" if same else "title_changed"
        db.add(_event(kind, reason, detail, title_id=title, episode_id=episode, media_file_id=file))
