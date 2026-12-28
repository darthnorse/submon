from collections import Counter, defaultdict
from collections.abc import Collection, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import PurePath
from typing import Any, Literal, Self

from sqlalchemy import (
    ColumnElement,
    ColumnExpressionArgument,
    FromClause,
    Row,
    Select,
    and_,
    case,
    delete,
    func,
    insert,
    or_,
    select,
    type_coerce,
    update,
)
from sqlalchemy.orm import Session

from submon.db.engine import among, lock_writes, one_moment
from submon.db.models import (
    CheckState,
    Coverage,
    CoverageDay,
    Health,
    Identity,
    MediaFile,
    MediaFileTitle,
    ProbeState,
    Profile,
    ProfileRule,
    ProfileSource,
    Root,
    ServerSubtitle,
    SubtitleFile,
    SubtitleVideo,
    Track,
    TrackFacts,
    TrackKind,
)
from submon.kinds import Match, MediaKind, OnServer
from submon.library.languages import is_picture
from submon.profiles.assign import Assignments, other_picks
from submon.profiles.evaluate import evaluate, what_matters
from submon.profiles.model import Facts, Outcome, Policy, Rule, Status, Sub, as_stored

_WORST_FIRST = (
    Status.MISSING,
    Status.UNKNOWN,
    Status.EXTERNAL,
    Status.EMBEDDED,
    Status.BOTH,
    Status.NOT_NEEDED,
)
"""Of a video with several files the first in this order counts, so `both` needs both in each of them."""

_READ = (ProbeState.OK, ProbeState.PARTIAL)
_COMMENTARY = "commentary"
COUNTS = and_(SubtitleFile.match == Match.EXACT, SubtitleFile.missing_since.is_(None))
"""Which subtitle files can satisfy a rule."""

type Counts = dict[Status, int]
type Segment = Literal["embedded", "external", "missing", "unknown", "not_needed"]

SEGMENTS: Mapping[Segment, tuple[Status, ...]] = {
    "embedded": (Status.EMBEDDED, Status.BOTH),
    "external": (Status.EXTERNAL,),
    "missing": (Status.MISSING,),
    "unknown": (Status.UNKNOWN,),
    "not_needed": (Status.NOT_NEEDED,),
}
"""How the owner sees the statuses in counts, bars and filters. Each belongs to one."""


class ProfileChanged(Exception):
    """Somebody saved the profile since it was read."""


@dataclass(frozen=True)
class Impact:
    """How many videos have each status, by language in the order of the rules. Optional ones too."""

    now: Mapping[str, Counts]
    after: Mapping[str, Counts]


type Wanted = tuple[str, bool]
"""A language, and whether it is required."""


@dataclass(frozen=True)
class PickImpact:
    """What a profile picked for titles would change."""

    videos: int
    titles_changed: int
    """Those with a present file that would get another profile than the one in effect."""
    videos_changed: int
    picks: int
    """How many titles have a file, missing ones included, that something else is picked for."""
    now: Mapping[Wanted, Counts]
    after: Mapping[Wanted, Counts]


@dataclass(frozen=True)
class TitleOutcome:
    """What a rule makes of the videos of a title."""

    rule: Rule
    counts: Counts
    only: Outcome | None
    """When the title has a single video. Of several files the worst one."""


@dataclass(frozen=True)
class Tally:
    """How many videos are in each segment."""

    embedded: int = 0
    external: int = 0
    missing: int = 0
    unknown: int = 0
    not_needed: int = 0

    @classmethod
    def of(cls, counts: Mapping[Status, int]) -> Self:
        return cls(**{name: sum(counts.get(each, 0) for each in SEGMENTS[name]) for name in SEGMENTS})

    @property
    def percent(self) -> int | None:
        """Rounded down, so that 100 means all. None when no video needs the language."""
        present = self.embedded + self.external
        needed = present + self.missing + self.unknown
        return present * 100 // needed if needed else None


@dataclass(frozen=True)
class LeftOut:
    """Present files that are not in the coverage. Each is counted once, for the first of these reasons."""

    unavailable: int
    unidentified: int
    unassigned: int


@dataclass(frozen=True)
class Evidence:
    choice: str | None
    tracks: tuple[int, ...]
    """By their `stream_index`."""
    subtitles: tuple[int, ...]
    on_server: tuple[int, ...] = ()
    waits_for: tuple[int, ...] = ()
    """Of the subtitles that only the media server has, those that decide whether it is satisfied."""


def load_policy(db: Session, profile_id: int) -> Policy:
    return _load_profiles(db, [profile_id])[profile_id].policy


def save_policy(db: Session, profile_id: int, policy: Policy, *, version: int) -> None:
    """Raises ProfileChanged unless `version` is still the one of the profile."""
    same = update(Profile).where(Profile.id == profile_id, Profile.version == version)
    values = {
        "version": version + 1,
        "count_text": policy.count_text,
        "count_picture": policy.count_picture,
        "hearing_impaired": policy.hearing_impaired,
    }
    if db.scalar(same.values(values).returning(Profile.id)) is None:
        raise ProfileChanged
    # Deleting a rule deletes its coverage at once. Those that stay show the old one until the refresh.
    stored = {
        rule.language: rule
        for rule in db.scalars(select(ProfileRule).where(ProfileRule.profile_id == profile_id))
    }
    for language in stored.keys() - {rule.language for rule in policy.rules}:
        db.delete(stored[language])
    for position, rule in enumerate(policy.rules):
        row = stored.get(rule.language) or ProfileRule(profile_id=profile_id, language=rule.language)
        row.position, row.choices = position, list(rule.choices)
        row.required, row.unless_audio = rule.required, rule.unless_audio
        db.add(row)
    db.flush()
    mark_stale(db, profile_id=profile_id)


def mark_stale(
    db: Session,
    *,
    profile_id: int | None = None,
    root_id: int | None = None,
    by_default: bool = False,
) -> None:
    """Marks the files that fit all that is given, so every file without any. `by_default`: those that have
    the default profile, or none, which are the ones that another default changes."""
    conditions: list[ColumnElement[bool]] = []
    if profile_id is not None:
        conditions.append(MediaFile.profile_id == profile_id)
    if root_id is not None:
        conditions.append(MediaFile.root_id == root_id)
    if by_default:
        source = MediaFile.profile_source
        conditions.append(or_(source == ProfileSource.DEFAULT, source.is_(None)))
    db.execute(update(MediaFile).where(*conditions).values(coverage_stale=True))


def refresh(db: Session, *, limit: int = 2000) -> int:
    """Calculates the coverage of files marked for it, and gives how many are left.

    Nobody else can write until the caller commits, which should be at once.
    """
    marked = select(MediaFile.id).where(MediaFile.coverage_stale).limit(limit)
    # First, because it takes the write lock: a change comes before all that is read here, or after the
    # commit, when it marks the file again.
    files = db.execute(
        update(MediaFile)
        .where(MediaFile.id.in_(marked))
        .values(coverage_stale=False)
        .returning(
            *(MediaFile.id, MediaFile.root_id, MediaFile.raw_path, MediaFile.missing_since),
            *(MediaFile.identity, MediaFile.version, MediaFile.tracks_version, MediaFile.probe_state),
            *(MediaFile.pinned_profile_id, MediaFile.profile_id, MediaFile.profile_source),
            MediaFile.facts_id,
        ),
        execution_options={"synchronize_session": False},
    ).all()
    if files:
        _calculate(db, files)
    return db.scalar(select(func.count(MediaFile.id)).where(MediaFile.coverage_stale)) or 0


def video_columns(kind: Any, file_id: Any) -> list[Any]:
    """The columns that are the same for all files of a video: `kind` as it is given, `title_id`, `episode_id`
    and `file_id`.

    A video is a movie or an episode, whatever number of files it has. In a series, a file without an
    episode number is one of its own, and only then has a `file_id`."""
    is_unnumbered = and_(kind == MediaKind.SERIES, MediaFileTitle.episode_id.is_(None))
    own = case((is_unnumbered, file_id)).label("file_id")
    return [kind, MediaFileTitle.title_id, MediaFileTitle.episode_id, own]


def per_video(
    *where: ColumnExpressionArgument[bool], files: FromClause = Coverage.__table__, by_profile: bool = False
) -> Select[Any]:
    """The status of each video in each language: `kind`, `title_id`, `episode_id`, `file_id`, `language`,
    `status`, and `profile_id` when parted by it. `where` chooses among the files, such as
    `Coverage.required`."""
    of = files.c
    columns = [
        *video_columns(of.kind, of.media_file_id),
        of.language,
        *([of.profile_id] if by_profile else []),
    ]
    places = case({status: place for place, status in enumerate(_WORST_FIRST)}, value=of.status)
    worst = case({place: str(status) for place, status in enumerate(_WORST_FIRST)}, value=func.min(places))
    return (
        select(*columns, type_coerce(worst, Coverage.status.type).label("status"))
        .select_from(files.join(MediaFileTitle, MediaFileTitle.media_file_id == of.media_file_id))
        .where(*where)
        .group_by(*columns)
    )


def in_scope(
    kind: MediaKind | None = None, language: str | None = None, profile_id: int | None = None
) -> list[ColumnElement[bool]]:
    """For `per_video`: what the overview counts, and the lists behind its numbers show."""
    where: list[ColumnElement[bool]] = [Coverage.required.is_(True)]
    if kind is not None:
        where.append(Coverage.kind == kind)
    if language is not None:
        where.append(Coverage.language == language)
    if profile_id is not None:
        where.append(Coverage.profile_id == profile_id)
    return where


def count_statuses(db: Session, videos: Select[Any], *by: str) -> defaultdict[tuple[Any, ...], Counts]:
    """Counts the rows of `per_video` for each combination of the columns named in `by`."""
    of = videos.subquery().c
    columns = [of[name] for name in by]
    found: defaultdict[tuple[Any, ...], Counts] = defaultdict(Counter)
    for *key, status, count in db.execute(
        select(*columns, of.status, func.count()).group_by(*columns, of.status)
    ):
        found[tuple(key)][status] = count
    return found


def rule_languages(db: Session) -> Sequence[Row[int, str, list[str], bool]]:
    """`profile_id`, `language`, `choices` and `required` of all rules in the order of their profile.
    The default profile comes first."""
    return db.execute(
        select(ProfileRule.profile_id, ProfileRule.language, ProfileRule.choices, ProfileRule.required)
        .join(Profile, Profile.id == ProfileRule.profile_id)
        .order_by(Profile.is_default.desc(), Profile.id, ProfileRule.position)
    ).all()


def preview(db: Session, profile_id: int, policy: Policy) -> Impact:
    """What saving the policy would change, for the files as they were last calculated. Writes nothing."""
    with one_moment(db):
        return _preview(db, profile_id, policy)


def _preview(db: Session, profile_id: int, policy: Policy) -> Impact:
    current = load_policy(db, profile_id)
    used = MediaFile.profile_id == profile_id
    of_one = (
        select(func.group_concat(MediaFile.facts_id.distinct()).label("facts"))
        .join(MediaFileTitle, MediaFileTitle.media_file_id == MediaFile.id)
        .join(Root, Root.id == MediaFile.root_id)
        .where(used, MediaFile.facts_id.is_not(None))
        .group_by(*video_columns(Root.media_type, MediaFile.id))
        .subquery()
    )
    videos = [
        ([int(id) for id in ids.split(",")], count)
        for ids, count in db.execute(select(of_one.c.facts, func.count()).group_by(of_one.c.facts))
    ]
    stored = select(TrackFacts.id, TrackFacts.facts).where(
        TrackFacts.id.in_(select(MediaFile.facts_id).where(used))
    )
    facts = {id: _from_json(found) for id, found in db.execute(stored)}

    def count(rule: Rule, policy: Policy) -> Counts:
        alone = replace(policy, rules=(rule,))
        known: dict[Hashable, Outcome] = {}
        outcomes = {}
        for id, found in facts.items():
            key = what_matters(found, rule)
            if key not in known:
                [known[key]] = evaluate(found, alone)
            outcomes[id] = known[key]
        counts: Counts = dict.fromkeys(Status, 0)
        for ids, number in videos:
            counts[_worst([outcomes[id] for id in ids]).status] += number
        return counts

    now = {rule: count(rule, current) for rule in current.rules}
    same_options = replace(current, rules=()) == replace(policy, rules=())
    kept = now if same_options else {}
    return Impact(
        now={rule.language: counts for rule, counts in now.items()},
        after={rule.language: kept[rule] if rule in kept else count(rule, policy) for rule in policy.rules},
    )


def preview_pick(db: Session, titles: Collection[int], profile_id: int | None) -> PickImpact:
    """What picking the profile for these titles, or None, would change. Writes nothing.

    Files marked for a refresh are read anew, so that this also holds right after another change."""
    with one_moment(db):
        return _preview_pick(db, titles, profile_id)


def _preview_pick(db: Session, titles: Collection[int], profile_id: int | None) -> PickImpact:
    rows = db.execute(
        select(
            *(MediaFile.id, MediaFile.root_id, MediaFile.raw_path, MediaFile.missing_since),
            *(MediaFile.identity, MediaFile.version, MediaFile.tracks_version, MediaFile.probe_state),
            *(MediaFile.pinned_profile_id, MediaFile.facts_id, MediaFile.coverage_stale, Root.health),
            *video_columns(Root.media_type, MediaFile.id),
        )
        .join(MediaFileTitle, MediaFileTitle.media_file_id == MediaFile.id)
        .join(Root, Root.id == MediaFile.root_id)
        .where(among(MediaFileTitle.title_id, titles), MediaFile.missing_since.is_(None))
    ).all()
    assignments = Assignments(db)
    effective = {
        file.id: tuple(
            assignments.profile_of(file.root_id, file.raw_path, picked)[0]
            for picked in (file.pinned_profile_id, profile_id)
        )
        for file in rows
    }

    in_order = sorted(rule_languages(db), key=lambda rule: rule.profile_id != profile_id)
    places = {language: place for place, language in enumerate(dict.fromkeys(r.language for r in in_order))}
    policies = {
        id: profile.policy
        for id, profile in _load_profiles(db, {rule.profile_id for rule in in_order}).items()
    }
    files = {file.id: file for file in rows if _can_count(file, file.health)}
    anew = [file for file in files.values() if file.coverage_stale or file.facts_id is None]
    # Those that are read anew have no facts of their own yet, so the file stands for them.
    keys = {id: file.facts_id for id, file in files.items()} | {file.id: -file.id for file in anew}
    stored = select(TrackFacts.id, TrackFacts.facts).where(among(TrackFacts.id, set(keys.values())))
    facts = {id: _from_json(found) for id, found in db.execute(stored)}
    facts |= {-id: found.facts for id, found in _find(db, anew).items()}

    def count(which: int) -> dict[Wanted, Counts]:
        known: dict[tuple[int, int], list[tuple[Wanted, int]]] = {}
        worst: dict[tuple[Wanted, Hashable], int] = {}
        for row in rows:
            id = effective[row.id][which]
            if id not in policies or row.id not in files:
                continue
            same = id, keys[row.id]
            if same not in known:
                policy = policies[id]
                outcomes = zip(policy.rules, evaluate(facts[keys[row.id]], policy), strict=True)
                known[same] = [
                    ((rule.language, rule.required), _WORST_FIRST.index(outcome.status))
                    for rule, outcome in outcomes
                ]
            video = row.title_id, row.episode_id, row.file_id
            for wanted, place in known[same]:
                worst[wanted, video] = min(worst.get((wanted, video), place), place)
        counts: defaultdict[Wanted, Counts] = defaultdict(Counter)
        for (wanted, _), place in worst.items():
            counts[wanted][_WORST_FIRST[place]] += 1
        return {
            wanted: counts[wanted]
            for wanted in sorted(counts, key=lambda wanted: (places[wanted[0]], not wanted[1]))
        }

    changed = [row for row in rows if effective[row.id][0] != effective[row.id][1]]
    videos, videos_changed = (
        len({(row.title_id, row.episode_id, row.file_id) for row in some}) for some in (rows, changed)
    )
    return PickImpact(
        videos=videos,
        titles_changed=len({row.title_id for row in changed}),
        videos_changed=videos_changed,
        picks=len(other_picks(db, titles, profile_id)),
        now=count(0),
        after=count(1),
    )


def preview_title(db: Session, title_id: int, policy: Policy) -> list[TitleOutcome]:
    """What the policy would make of a title, whichever profile it has."""
    rows = db.execute(
        select(
            *(MediaFile.id, MediaFile.version, MediaFile.tracks_version, MediaFile.probe_state),
            *video_columns(Root.media_type, MediaFile.id),
        )
        .join(MediaFileTitle, MediaFileTitle.media_file_id == MediaFile.id)
        .join(Root, Root.id == MediaFile.root_id)
        .where(
            MediaFileTitle.title_id == title_id,
            MediaFile.missing_since.is_(None),
            MediaFile.identity == Identity.KNOWN,
            Root.health == Health.OK,
        )
        .order_by(MediaFile.path, MediaFile.id)
    ).all()
    files = {row.id: row for row in rows}
    outcomes = {id: evaluate(found.facts, policy) for id, found in _find(db, list(files.values())).items()}
    videos = defaultdict(list)
    for row in rows:
        videos[row.episode_id, row.file_id].append(outcomes[row.id])
    found = []
    for place, rule in enumerate(policy.rules):
        worst = [_worst([of_file[place] for of_file in of_video]) for of_video in videos.values()]
        counts = Counter(outcome.status for outcome in worst)
        found.append(TitleOutcome(rule, counts, worst[0] if len(worst) == 1 else None))
    return found


def count_languages(db: Session) -> dict[str, int]:
    """How many present files have each language, without its region, as audio or as a subtitle."""

    def base(tag: Any) -> ColumnElement[str]:
        return func.substr(tag, 1, func.instr(tag.concat("-"), "-") - 1).label("language")

    present = MediaFile.missing_since.is_(None)
    inside = (
        select(MediaFile.id, base(Track.language))
        .join(Track, Track.media_file_id == MediaFile.id)
        .where(
            *(present, HAS_TRACKS, Track.language.is_not(None)),
            or_(Track.kind != TrackKind.AUDIO, ~IS_COMMENTARY),
        )
    )
    beside = (
        select(MediaFile.id, base(SubtitleFile.language))
        .join(SubtitleVideo, SubtitleVideo.media_file_id == MediaFile.id)
        .join(SubtitleFile, SubtitleFile.id == SubtitleVideo.subtitle_file_id)
        .where(present, COUNTS, LANGUAGE_IS_KNOWN)
    )
    # A union has each file once for a language.
    found = inside.union(beside).subquery()
    return dict(db.execute(select(found.c.language, func.count()).group_by(found.c.language)).all())


def left_out(db: Session, kind: MediaKind | None = None) -> LeftOut:
    away = Root.health != Health.OK
    unidentified = and_(~away, MediaFile.identity != Identity.KNOWN)
    # Before its first refresh no file has a profile.
    settled = and_(MediaFile.profile_id.is_(None), ~MediaFile.coverage_stale)
    unassigned = and_(~away, MediaFile.identity == Identity.KNOWN, settled)
    reasons = {"unavailable": away, "unidentified": unidentified, "unassigned": unassigned}
    counts = (func.count(case((reason, 1))).label(name) for name, reason in reasons.items())
    files = select(*counts).select_from(MediaFile).join(Root, Root.id == MediaFile.root_id)
    if kind:
        files = files.where(Root.media_type == kind)
    return LeftOut(**db.execute(files.where(MediaFile.missing_since.is_(None))).mappings().one())


def record_day(db: Session, today: date) -> bool:
    """Keeps the counts of the required languages, for each profile and for all together, in place of what
    this day had.

    While a root is away its videos are not counted, and the day would seem to have lost them. Nothing is
    changed then, nor while a file is marked for a refresh, and False given.
    """
    lock_writes(db)
    away = select(Root.id).where(Root.health != Health.OK)
    marked = select(MediaFile.id).where(MediaFile.coverage_stale)
    if db.scalar(select(or_(away.exists(), marked.exists()))):
        return False
    db.execute(delete(CoverageDay).where(CoverageDay.day == today))
    for by_profile in (True, False):
        videos = per_video(*in_scope(), by_profile=by_profile).subquery().c
        combination = [videos.kind, videos.language, *([videos.profile_id] if by_profile else [])]
        counts = [func.count(case((videos.status == status, 1))).label(status.value) for status in Status]
        rows = db.execute(select(*combination, *counts).group_by(*combination)).mappings().all()
        if rows:
            shared = {"day": today, "all_profiles": not by_profile}
            db.execute(insert(CoverageDay), [{**shared, **row} for row in rows])
    return True


def evidence(db: Session, files: Sequence[Any], stored: Iterable[Coverage]) -> dict[int, Evidence]:
    """What satisfies the rules of some `files`, by the id of their coverage. Left out is what no longer has
    the stored status, until the refresh stores the new one."""
    stored = list(stored)
    found = _find(db, files)
    profiles = _load_profiles(db, {row.profile_id for row in stored})
    outcomes = {
        (file, profile): dict(
            zip(
                profiles[profile].rule_ids, evaluate(found[file].facts, profiles[profile].policy), strict=True
            )
        )
        for file, profile in {(row.media_file_id, row.profile_id) for row in stored}
    }
    explained = {}
    for row in stored:
        outcome = outcomes[row.media_file_id, row.profile_id][row.rule_id]
        if (outcome.status, outcome.reason) == (row.status, row.reason):
            explained[row.id] = found[row.media_file_id].evidence(outcome)
    return explained


def awaited(db: Session, file: MediaFile) -> set[int]:
    """The subtitles of the media server that decide whether the video lacks a language, by what is known
    now, whatever coverage is stored."""
    if file.profile_id is None:
        return set()
    found = _find(db, [file])[file.id]
    outcomes = evaluate(found.facts, load_policy(db, file.profile_id))
    return {id for outcome in outcomes for id in found.evidence(outcome).waits_for}


def has_tracks(file: Any) -> bool:
    """Whether the stored tracks are those of the file as it is now. There may be more in a `partial` one."""
    return file.probe_state in _READ and file.tracks_version == file.version


HAS_TRACKS = and_(MediaFile.probe_state.in_(_READ), MediaFile.tracks_version == MediaFile.version)
"""`has_tracks` for a query."""


def is_commentary(title: str | None) -> bool:
    return _COMMENTARY in (title or "").casefold()


IS_COMMENTARY = func.coalesce(Track.title, "").icontains(_COMMENTARY)
"""`is_commentary` for a query."""


def language_of(sub: Any) -> tuple[str | None, str | None]:
    """The language of a subtitle file, or None and why it is not known."""
    if sub.check_state is CheckState.PENDING:
        # Until it is checked it may still show the language it had before.
        return None, "pending"
    return sub.language, None if sub.language else sub.review_reason


LANGUAGE_IS_KNOWN = and_(SubtitleFile.language.is_not(None), SubtitleFile.check_state != CheckState.PENDING)
"""For a query: whether `language_of` gives a language."""


def state_on_server(held: ServerSubtitle, version: int) -> OnServer:
    """`version` is that of the video now."""
    return held.state if held.file_version == version else OnServer.WAITING


def forget_unused_facts(db: Session) -> None:
    used = select(MediaFile.id).where(MediaFile.facts_id == TrackFacts.id)
    db.execute(delete(TrackFacts).where(~used.exists()), execution_options={"synchronize_session": False})


@dataclass(frozen=True)
class _Profile:
    policy: Policy
    rule_ids: tuple[int, ...]


def _worst(outcomes: Sequence[Outcome]) -> Outcome:
    if len(outcomes) == 1:
        return outcomes[0]
    return min(outcomes, key=lambda outcome: _WORST_FIRST.index(outcome.status))


def _load_profiles(db: Session, ids: Iterable[int]) -> dict[int, _Profile]:
    ids = set(ids)
    rules: defaultdict[int, list[ProfileRule]] = defaultdict(list)
    wanted = select(ProfileRule).where(ProfileRule.profile_id.in_(ids)).order_by(ProfileRule.position)
    for rule in db.scalars(wanted):
        rules[rule.profile_id].append(rule)
    return {
        row.id: _Profile(
            Policy(
                tuple(
                    Rule(rule.language, tuple(rule.choices), rule.required, rule.unless_audio)
                    for rule in rules[row.id]
                ),
                row.count_text,
                row.count_picture,
                row.hearing_impaired,
            ),
            tuple(rule.id for rule in rules[row.id]),
        )
        for row in db.scalars(select(Profile).where(Profile.id.in_(ids)))
    }


def _calculate(db: Session, files: Sequence[Any]) -> None:
    assignments = Assignments(db)
    roots = {row.id: row for row in db.execute(select(Root.id, Root.health, Root.media_type))}
    effective = {
        file.id: assignments.profile_of(file.root_id, file.raw_path, file.pinned_profile_id) for file in files
    }
    counted = {
        file.id: (file, profile_id)
        for file in files
        if (profile_id := effective[file.id][0]) is not None and _can_count(file, roots[file.root_id].health)
    }
    facts = {id: found.facts for id, found in _find(db, [file for file, _ in counted.values()]).items()}
    facts_ids = _store_facts(db, set(facts.values()))
    changes = []
    for file in files:
        profile_id, source = effective[file.id]
        facts_id = facts_ids[facts[file.id]] if file.id in facts else None
        if (file.profile_id, file.profile_source, file.facts_id) != (profile_id, source, facts_id):
            changes.append(
                {"id": file.id, "profile_id": profile_id, "profile_source": source, "facts_id": facts_id}
            )
    if changes:
        db.execute(update(MediaFile), changes)

    profiles = _load_profiles(db, {profile_id for _, profile_id in counted.values()})
    known: dict[tuple[int, Facts], tuple[Outcome, ...]] = {}
    rows = []
    for file, profile_id in counted.values():
        profile = profiles[profile_id]
        same = profile_id, facts[file.id]
        if same not in known:
            known[same] = evaluate(facts[file.id], profile.policy)
        for rule_id, rule, outcome in zip(profile.rule_ids, profile.policy.rules, known[same], strict=True):
            rows.append(
                {
                    "media_file_id": file.id,
                    "rule_id": rule_id,
                    "language": rule.language,
                    "kind": roots[file.root_id].media_type,
                    "profile_id": profile_id,
                    "required": rule.required,
                    "status": outcome.status,
                    "reason": outcome.reason,
                }
            )
    old = delete(Coverage).where(among(Coverage.media_file_id, effective))
    db.execute(old, execution_options={"synchronize_session": False})
    if rows:
        db.execute(insert(Coverage), rows)


def _can_count(file: Any, health: Health) -> bool:
    """Whether a file is in the coverage once it has a profile. `health` is that of its root."""
    return file.missing_since is None and file.identity is Identity.KNOWN and health is Health.OK


@dataclass(frozen=True)
class _Found:
    """What is known of a file, and where it was found."""

    read: bool
    audio: list[tuple[str | None, int]] = field(default_factory=list)
    inside: list[tuple[Sub, int]] = field(default_factory=list)
    beside: list[tuple[Sub, int]] = field(default_factory=list)
    on_server: list[tuple[Sub, int]] = field(default_factory=list)

    @property
    def facts(self) -> Facts:
        subs = (sub for sub, _ in (*self.inside, *self.beside, *self.on_server))
        return Facts(self.read, tuple(language for language, _ in self.audio), tuple(subs))

    def evidence(self, outcome: Outcome) -> Evidence:
        return Evidence(
            outcome.choice,
            tuple(index for what, index in (*self.audio, *self.inside) if what in outcome.by),
            tuple(id for sub, id in self.beside if sub in outcome.by),
            tuple(id for sub, id in self.on_server if sub in outcome.by),
            tuple(id for sub, id in self.on_server if sub in outcome.waits_for),
        )


def _find(db: Session, files: Sequence[Any]) -> dict[int, _Found]:
    """What is known of each file now. Tracks of another version of it are left out."""
    found = {file.id: _Found(has_tracks(file) and file.probe_state is ProbeState.OK) for file in files}
    read = [file.id for file in files if has_tracks(file)]
    columns = (Track.media_file_id, Track.stream_index, Track.kind, Track.language, Track.title, Track.form)
    for track in db.execute(select(*columns, Track.is_text).where(among(Track.media_file_id, read))):
        if track.kind is TrackKind.SUBTITLE:
            reason = None if track.language else "no_tag"
            sub = Sub(track.language, track.form, track.is_text, external=False, reason=reason)
            found[track.media_file_id].inside.append((sub, track.stream_index))
        elif not is_commentary(track.title):
            found[track.media_file_id].audio.append((track.language, track.stream_index))

    beside = (
        select(
            *(SubtitleVideo.media_file_id, SubtitleFile.id, SubtitleFile.path, SubtitleFile.form),
            *(SubtitleFile.language, SubtitleFile.check_state, SubtitleFile.review_reason),
        )
        .join(SubtitleFile, SubtitleFile.id == SubtitleVideo.subtitle_file_id)
        .where(
            among(SubtitleVideo.media_file_id, [file.id for file in files]),
            COUNTS,
        )
    )
    for row in db.execute(beside):
        language, reason = language_of(row)
        is_text = not is_picture(PurePath(row.path))
        sub = Sub(language, row.form, is_text, external=True, reason=reason)
        found[row.media_file_id].beside.append((sub, row.id))

    versions = {file.id: file.version for file in files}
    for held in db.scalars(select(ServerSubtitle).where(among(ServerSubtitle.media_file_id, versions))):
        state = state_on_server(held, versions[held.media_file_id])
        if state is not OnServer.BESIDE:
            sub = Sub(held.language, held.form, True, external=True, on_server=state)
            found[held.media_file_id].on_server.append((sub, held.id))
    return found


def _store_facts(db: Session, facts: set[Facts]) -> dict[Facts, int]:
    by_key = {found.key(): found for found in facts}
    columns = (TrackFacts.key, TrackFacts.id)
    ids = dict(db.execute(select(*columns).where(among(TrackFacts.key, by_key))).all())
    new = [{"key": key, "facts": _to_json(found)} for key, found in by_key.items() if key not in ids]
    if new:
        ids |= dict(db.execute(insert(TrackFacts).returning(*columns), new).all())
    return {found: ids[key] for key, found in by_key.items()}


def _to_json(facts: Facts) -> dict[str, Any]:
    return {"read": facts.read, "audio": facts.audio, "subs": [as_stored(sub) for sub in facts.subs]}


def _from_json(stored: Mapping[str, Any]) -> Facts:
    return Facts(stored["read"], tuple(stored["audio"]), tuple(Sub(*sub) for sub in stored["subs"]))
