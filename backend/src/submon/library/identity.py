"""Decides which of the server's titles are one, and which title of the database that is. Reads nothing."""

from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property

from submon.db.models import MediaKind
from submon.names.fold import fold
from submon.servers.base import Title

type Spot = tuple[int, int]
"""Season and episode number."""

_MOST_WITH_ONE_ID = 5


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
    pin: int | None
    pin_before_merge: int | None
    source: str | None
    ids: dict[str, str]
    parent: Known | None = None
    """The title this one was merged into. Its own ids, references and pin wait in case that was a mistake."""
    refs: set[str] = field(default_factory=set)
    files: set[int] = field(default_factory=set)

    def above(self) -> Iterator[Known]:
        title = self.parent
        while title:
            yield title
            title = title.parent

    def shares_file(self, files: set[int]) -> bool:
        """While it is merged, its files are with the title above it."""
        return any(not title.files.isdisjoint(files) for title in (self, *self.above()))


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
    corrected: list[Known] = field(default_factory=list)
    """Titles that were another film until now. A file the server does not list must not follow them here."""
    title_id: int | None = None
    source: Offer | None = None
    """Gives the name, description and pictures. None when they must stay as they are for now."""

    @cached_property
    def files(self) -> set[int]:
        return set().union(*(offer.files for offer in self.offers))

    @cached_property
    def rank(self) -> tuple[int, str]:
        return min(offer.rank for offer in self.offers)

    @property
    def merged(self) -> list[Known]:
        """Titles that become part of the first one, and are not yet part of any here."""
        homes = set(self.homes)
        return [title for title in self.homes[1:] if title.parent not in homes]


def resolve(offers: Sequence[Offer], known: Sequence[Known], *, certain: bool, prefix: str) -> list[Group]:
    """All must be of one kind. Offers that are neither known nor on the disk are left out.

    Offers are joined only by the ids the server gives now. What was stored tells which title of the
    database a group is, in this order: the server's own reference, a file, a stored id, and a title that
    one was merged into.

    `certain` is whether the server listed everything it has. `prefix` begins its references.
    """
    widespread = _widespread_ids(offers)
    groups = _join(offers, widespread)
    claims = _Claims(groups, known, widespread)
    claims.by_ref()
    claims.by_files()
    claims.by_id()
    claims.by_merge()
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
        if group.homes and not certain:
            stored = group.homes[0].ids.items()
            group.ids = {name: id for name, id in stored if (name, id) not in given} | group.ids
        group.source = _source(group, listed, certain, prefix)
    if certain:
        claims.find_corrected()
    for key, group in owners.items():
        group.keys[key] = None
    return groups


def id_keys(ids: Mapping[str, str]) -> set[str]:
    return {f"{name}:{id}" for name, id in ids.items()}


def _widespread_ids(offers: Sequence[Offer]) -> set[tuple[str, str]]:
    """Ids of too many titles that are evidently different, so they say nothing about any of them."""
    beside: defaultdict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    for offer in offers:
        for item in offer.ids.items():
            beside[item] |= offer.ids.items()
    return {
        item
        for item, others in beside.items()
        if max(Counter(name for name, _ in others).values()) > _MOST_WITH_ONE_ID
    }


def _join(offers: Sequence[Offer], widespread: set[tuple[str, str]]) -> list[Group]:
    """Joins what shares an id, unless another id of the same kind differs."""
    holding: defaultdict[tuple[str, str], list[Group]] = defaultdict(list)
    groups: list[Group] = []
    # Sorted, so that the outcome does not depend on the order of the server's list.
    for offer in sorted(offers, key=lambda offer: offer.rank):
        joined = Group(dict(offer.ids), [offer])
        for item in offer.ids.items():
            for group in holding[item]:
                if not group.absorbed and _agree(joined.ids, group.ids):
                    group.absorbed = True
                    joined.ids |= group.ids
                    joined.offers = group.offers + joined.offers
        groups.append(joined)
        for item in joined.ids.items():
            if item not in widespread:
                holding[item] = [group for group in holding[item] if not group.absorbed] + [joined]
    return sorted((group for group in groups if not group.absorbed), key=lambda group: group.rank)


class _Claims:
    def __init__(
        self, groups: Sequence[Group], known: Sequence[Known], widespread: set[tuple[str, str]]
    ) -> None:
        self._groups = groups
        self._known = known
        self._widespread = widespread
        self._by_ref = {ref: title for title in known for ref in title.refs}
        self._holder: dict[Known, Group] = {}
        listed = set().union(*(group.files for group in groups))
        self._waiting = {title for title in known if not title.files <= listed}
        """Titles with a file that is on the disk but that the server does not list. That file must not get
        the name of another item that has an id by mistake."""

    def holder(self, offer: Offer, group: Group) -> Known | None:
        """The title that keeps the reference, so that a merged one is found again when the two part."""
        title = self._by_ref.get(offer.key)
        if title is None or self._holder.get(title) is not group or title is group.homes[0]:
            return None
        return title

    def by_ref(self) -> None:
        """A title stays with the reference that last described it, also when an older one comes back."""
        claims: defaultdict[Known, list[tuple[bool, Group]]] = defaultdict(list)
        for group in self._groups:
            for offer in group.offers:
                home = self._by_ref.get(offer.key)
                if home and _confirms(home, offer):
                    claims[home].append((offer.key != home.source, group))
        for title in self._known:
            if title in claims:
                self._give(title, min(claims[title], key=lambda claim: claim[0])[1])

    def by_files(self) -> None:
        """For an item the server lists under a new reference, or a new server."""
        by_file: defaultdict[int, list[Group]] = defaultdict(list)
        for group in self._groups:
            if not group.homes:
                for file in group.files:
                    by_file[file].append(group)
        for title in self._known:
            if title in self._holder:
                continue
            # The server may have sorted one file of a show into another show, which must not take the title.
            shared = Counter(
                group
                for file in title.files
                for group in by_file[file]
                if not _contradict(title.ids, group.ids)
            )
            if shared:
                order = {group: (not _share_id(title.ids, group.ids), -shared[group]) for group in shared}
                self._give(title, min(shared, key=lambda group: (order[group], group.rank)))

    def by_id(self) -> None:
        """Not for a title with a file that is unlisted or in a new item: its pin goes with the files.
        One that was merged needs a file from there, or a film that only now arrives would get its pin."""
        settled: set[int] = set()
        homeless: defaultdict[tuple[str, str], list[Group]] = defaultdict(list)
        for group in self._groups:
            if group.homes:
                settled |= group.files
                continue
            for item in group.ids.items():
                if item not in self._widespread:
                    homeless[item].append(group)
        for title in self._known:
            if title in self._holder or not title.files <= settled:
                continue
            shared = [
                group
                for item in title.ids.items()
                for group in homeless[item]
                if _agree(title.ids, group.ids) and (not title.parent or title.shares_file(group.files))
            ]
            if shared:
                self._give(title, min(shared, key=lambda group: group.rank))

    def by_merge(self) -> None:
        """A title others were merged into stays theirs when its own reference is gone.

        Not when the server gives fewer ids now: then the one that brought them may have been a mistake.
        """
        for group in self._groups:
            for home in tuple(group.homes):
                for title in home.above():
                    if self._holder.get(title) is group:
                        continue
                    if title in self._holder or title in self._waiting:
                        break
                    if not title.ids.items() <= group.ids.items():
                        break
                    self._give(title, group)

    def find_corrected(self) -> None:
        for title in self._known:
            held = next((other for other in (title, *title.above()) if other in self._holder), None)
            if held:
                group = self._holder[held]
                if _contradict(held.ids, group.ids) and not _share_id(title.ids, group.ids):
                    group.corrected.append(title)

    def _give(self, title: Known, group: Group) -> None:
        self._holder[title] = group
        group.homes.append(title)


def _confirms(title: Known, offer: Offer) -> bool:
    """A server that lost its database counts from the beginning again, so a reference needs a second sign."""
    return (
        _share_id(title.ids, offer.ids)
        or title.shares_file(offer.files)
        or (_agree(title.ids, offer.ids) and fold(title.name) == fold(offer.title.name))
    )


def _in_order(homes: list[Known]) -> list[Known]:
    together = set(homes)

    def order(title: Known) -> tuple[bool, bool, int]:
        # One that leaves the title it was merged into brings its own pin along.
        return title.parent in together, not (title.pin or title.pin_before_merge), title.id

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


def _contradict(some: Mapping[str, str], others: Mapping[str, str]) -> bool:
    """Ids that are absent, or only of other kinds, say nothing."""
    return not _share_id(some, others) and not _agree(some, others)


def _agree(some: Mapping[str, str], others: Mapping[str, str]) -> bool:
    return all(others.get(name, id) == id for name, id in some.items())
