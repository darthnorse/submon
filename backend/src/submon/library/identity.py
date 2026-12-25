"""Decides which of the server's titles are one, and which title of the database that is. Reads nothing."""

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from submon.db.models import MediaKind
from submon.names.fold import fold
from submon.servers.base import Title

type Spot = tuple[int, int]
"""Season and episode number."""


@dataclass(eq=False)
class Offer:
    """A title as the server lists it."""

    key: str
    kind: MediaKind
    title: Title
    ids: Mapping[str, str]
    files: set[int] = field(default_factory=set)
    episodes: dict[Spot, set[str]] = field(default_factory=dict)
    """The names given to each. Only some of them may be on the disk."""
    present: set[Spot] = field(default_factory=set)
    group: Group | None = None

    @property
    def rank(self) -> tuple[int, str]:
        return len(self.key), self.key


@dataclass(eq=False)
class Known:
    """A title as the database has it."""

    id: int
    kind: MediaKind
    name: str
    pinned: bool
    source: str | None
    ids: dict[str, str]
    parent: Known | None = None
    """The title this one was merged into. Its own ids, references and pin wait in case that was a mistake."""
    refs: dict[str, int] = field(default_factory=dict)
    """The server's references, with a number that is lower the longer one has belonged to this title."""
    files: set[int] = field(default_factory=set)

    def above(self) -> Iterator[Known]:
        title = self.parent
        while title:
            yield title
            title = title.parent

    def all_files(self) -> set[int]:
        """While it is merged, its files are with the title above it."""
        return self.files.union(*(title.files for title in self.above()))


@dataclass(eq=False)
class Group:
    """Everything that is one title."""

    ids: dict[str, str]
    """What the server gives now, and in the end also what is worth keeping of the ids stored before."""
    offers: list[Offer]
    homes: list[Known] = field(default_factory=list)
    """The titles of the database that this is, the one to use first."""
    absorbed: bool = False
    keys: dict[str, Known | None] = field(default_factory=dict)
    """Where each key belongs. None is the title this group gets."""
    title_id: int | None = None
    source: Offer | None = None
    """Gives the name, description and pictures. None when they must stay as they are for now."""

    @property
    def files(self) -> set[int]:
        return set().union(*(offer.files for offer in self.offers))

    @property
    def rank(self) -> tuple[int, str]:
        return min(offer.rank for offer in self.offers)

    @property
    def merged(self) -> list[Known]:
        """Titles that become part of the first one, and are not yet part of another one here."""
        return [title for title in self.homes[1:] if title.parent not in self.homes]


def resolve(offers: Sequence[Offer], known: Sequence[Known], *, certain: bool, prefix: str) -> list[Group]:
    """All must be of one kind. Offers that are neither known nor on the disk are left out.

    Offers are joined only by the ids the server gives now. What was stored tells which title of the
    database a group is, in this order: the server's own reference or a file under the same name, a stored id,
    a title that one was merged into, and all files. The name alone never does.

    `certain` is whether the server listed everything it has. `prefix` begins its references.
    """
    groups = _join(offers)
    claims = _Claims(groups, known, prefix)
    claims.by_ref_or_name()
    claims.by_id()
    claims.by_merge()
    claims.by_files()
    groups = [group for group in groups if group.homes or group.files]
    listed = {offer.key for offer in offers}
    given = {item for offer in offers for item in offer.ids.items()}
    owners: dict[str, Group] = {}
    for group in groups:
        group.homes = _in_order(group.homes)
        for offer in group.offers:
            offer.group = group
        group.keys = {offer.key: claims.holder(offer, group) for offer in group.offers}
        for key in id_keys(group.ids):
            owners.setdefault(key, group)
        # An id the server took back would claim the film that really has it.
        if group.homes and not (certain and None in group.keys.values()):
            stored = group.homes[0].ids.items()
            group.ids = {name: id for name, id in stored if (name, id) not in given} | group.ids
        group.source = _source(group, listed, certain, prefix)
    for key, group in owners.items():
        group.keys[key] = None
    return groups


def id_keys(ids: Mapping[str, str]) -> set[str]:
    return {f"{name}:{id}" for name, id in ids.items()}


def _join(offers: Sequence[Offer]) -> list[Group]:
    """Joins what shares an id, unless another id of the same kind differs."""
    holding: defaultdict[tuple[str, str], list[Group]] = defaultdict(list)
    groups: list[Group] = []
    # Those with most ids come first, so that the outcome does not depend on the order of the server's list.
    for offer in sorted(offers, key=lambda offer: (-len(offer.ids), offer.rank)):
        joined = Group(dict(offer.ids), [offer])
        for item in offer.ids.items():
            for group in holding[item]:
                if not group.absorbed and _agree(joined.ids, group.ids):
                    group.absorbed = True
                    joined.ids |= group.ids
                    joined.offers = group.offers + joined.offers
        groups.append(joined)
        for item in joined.ids.items():
            holding[item] = [group for group in holding[item] if not group.absorbed] + [joined]
    return sorted((group for group in groups if not group.absorbed), key=lambda group: group.rank)


class _Claims:
    def __init__(self, groups: Sequence[Group], known: Sequence[Known], prefix: str) -> None:
        self._groups = groups
        self._known = known
        self._prefix = prefix
        self._by_ref = {ref: title for title in known for ref in title.refs}
        self._holder: dict[Known, Group] = {}

    def holder(self, offer: Offer, group: Group) -> Known | None:
        """The title that keeps the reference, so that a merged one is found again when the two part."""
        title = self._by_ref.get(offer.key)
        return title if title in group.homes[1:] else None

    def by_ref_or_name(self) -> None:
        """A title stays with its oldest reference. When that is gone, the server may have added the item
        again, so a file under the same name goes before the references that joined later."""
        named: defaultdict[tuple[int, str], list[Known]] = defaultdict(list)
        for title in self._known:
            for file in title.all_files():
                named[file, fold(title.name)].append(title)
        claims: defaultdict[Known, list[tuple[int, int, Group]]] = defaultdict(list)
        for group in self._groups:
            for offer in group.offers:
                home = self._by_ref.get(offer.key)
                if home and _confirms(home, offer):
                    age = home.refs[offer.key]
                    oldest = min(home.refs[ref] for ref in home.refs if ref.startswith(self._prefix))
                    claims[home].append((0 if age == oldest else 2, age, group))
                name = fold(offer.title.name)
                for title in {title for file in offer.files for title in named[file, name]}:
                    claims[title].append((1, 0, group))
        for title in self._known:
            if title in claims:
                self._give(title, min(claims[title], key=lambda claim: claim[:2])[2])

    def by_id(self) -> None:
        homeless: defaultdict[tuple[str, str], list[Group]] = defaultdict(list)
        for group in self._groups:
            if not group.homes:
                for item in group.ids.items():
                    homeless[item].append(group)
        for title in self._known:
            if title in self._holder:
                continue
            # What a merged title shares with the one it is part of is no sign that it is on its own again.
            above = [self._holder[other] for other in title.above() if other in self._holder]
            shared = [
                group
                for item in title.ids.items()
                if not any(item in group.ids.items() for group in above)
                for group in homeless[item]
                if _agree(title.ids, group.ids) and all(_agree(title.ids, home.ids) for home in group.homes)
            ]
            if shared:
                self._give(title, min(shared, key=lambda group: (-shared.count(group), group.rank)))

    def by_merge(self) -> None:
        """A title others were merged into stays theirs when its own reference is gone."""
        for group in self._groups:
            for home in tuple(group.homes):
                for title in home.above():
                    if title in group.homes:
                        continue
                    if title in self._holder or not _share_id(title.ids, group.ids):
                        break
                    if not _agree(title.ids, group.ids):
                        break
                    self._give(title, group)

    def by_files(self) -> None:
        """For titles without ids on a new server: the same one when it would otherwise lose all its files."""
        free = [title for title in self._known if title not in self._holder and not title.parent]
        by_file = {file: title for title in reversed(free) for file in title.files}
        for group in self._groups:
            files = group.files
            titles = {by_file[file] for file in files if file in by_file}
            if not group.homes and len(titles) == 1:
                [title] = titles
                if title not in self._holder and title.files <= files and not (title.ids and group.ids):
                    self._give(title, group)

    def _give(self, title: Known, group: Group) -> None:
        self._holder[title] = group
        group.homes.append(title)


def _confirms(title: Known, offer: Offer) -> bool:
    """A server that lost its database counts from the beginning again, so a reference needs a second sign."""
    return (
        _share_id(title.ids, offer.ids)
        or not title.all_files().isdisjoint(offer.files)
        or (_agree(title.ids, offer.ids) and fold(title.name) == fold(offer.title.name))
    )


def _in_order(homes: list[Known]) -> list[Known]:
    def order(title: Known) -> tuple[bool, bool, int]:
        return any(other in homes for other in title.above()), not title.pinned, title.id

    return sorted(homes, key=order)


def _source(group: Group, listed: set[str], certain: bool, prefix: str) -> Offer | None:
    current = group.homes[0].source if group.homes else None
    for offer in group.offers:
        if offer.key == current:
            return offer
    # Otherwise a library that cannot be read for a while would change the name back and forth.
    waits = not certain and current is not None and current.startswith(prefix) and current not in listed
    return None if waits else min(group.offers, key=lambda offer: offer.rank)


def _share_id(some: Mapping[str, str], others: Mapping[str, str]) -> bool:
    return not some.items().isdisjoint(others.items())


def _agree(some: Mapping[str, str], others: Mapping[str, str]) -> bool:
    return all(others.get(name, id) == id for name, id in some.items())
