from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import PurePosixPath

from fastapi import APIRouter
from sqlalchemy import ColumnElement, LargeBinary, case, cast, delete, func, select, tuple_, update
from sqlalchemy.orm import Session

from submon.api.errors import ApiError, not_found
from submon.api.schemas import (
    AssignedFolder,
    FoldersChange,
    Id,
    LanguageCounts,
    LanguageItem,
    NewProfile,
    Page,
    PolicyBody,
    PreviewBody,
    PreviewItem,
    ProfileChange,
    ProfileItem,
    RuleItem,
    TitlePreview,
    VariantItem,
)
from submon.api.service import Background, Database, Snapshot
from submon.db.engine import lock_writes
from submon.db.models import (
    Actor,
    Event,
    EventKind,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    Profile,
    ProfileAssignment,
    ProfileRule,
    Root,
)
from submon.kinds import CoverageStatus, MediaKind
from submon.names.fold import same_name
from submon.names.subtitle import name_code
from submon.names.tags import display_name, known_languages, language_name
from submon.profiles.coverage import (
    Tally,
    count_languages,
    load_policy,
    mark_stale,
    preview,
    preview_title,
    save_policy,
)
from submon.profiles.model import Policy, PolicyError, Rule, all_choices

_OPTIONS = ("count_text", "count_picture", "hearing_impaired")

type _Place = tuple[int, str]

router = APIRouter()


@router.get("/languages")
def list_languages(db: Snapshot) -> Page[LanguageItem]:
    files = count_languages(db)
    return Page.whole(
        [
            LanguageItem(
                code=code,
                name=language_name(code),
                name_code=name_code(code),
                variants=[VariantItem(code=tag, name=display_name(tag)) for tag in all_choices(code)],
                files=files.get(code, 0),
            )
            for code in known_languages()
        ]
    )


@router.get("/profiles")
def list_profiles(db: Snapshot) -> Page[ProfileItem]:
    """The default one first."""
    in_order = select(Profile).order_by(Profile.is_default.desc(), Profile.id)
    return Page.whole(_items(db, db.scalars(in_order).all()))


@router.post("/profiles", status_code=201)
def add_profile(body: NewProfile, db: Database, worker: Background) -> ProfileItem:
    policy = _policy(body)
    lock_writes(db)
    _refuse_taken(db, body.name)
    profile = Profile(name=body.name, version=0)
    db.add(profile)
    db.flush()
    save_policy(db, profile.id, policy, version=0)
    _record(db, profile, kind=EventKind.PROFILE_CREATED)
    return _saved(db, profile, worker)


@router.put("/profiles/{id}")
def change_profile(id: Id, body: ProfileChange, db: Database, worker: Background) -> ProfileItem:
    policy = _policy(body)
    profile = _to_change(db, id, body.version)
    _refuse_taken(db, body.name, but=id)
    before = load_policy(db, id)
    changes = _differences(before, policy)
    if body.name != profile.name:
        changes["name_before"] = profile.name
        profile.name = body.name
    if policy != before:
        save_policy(db, id, policy, version=body.version)
    else:
        profile.version += 1
    if body.make_default and not profile.is_default:
        changes["default_before"] = db.scalar(select(Profile.name).where(Profile.is_default))
        db.execute(update(Profile).where(Profile.is_default).values(is_default=False))
        profile.is_default = True
        mark_stale(db, by_default=True)
    if changes:
        _record(db, profile, kind=EventKind.PROFILE_CHANGED, **changes)
    return _saved(db, profile, worker)


@router.delete("/profiles/{id}", status_code=204)
def remove_profile(id: Id, db: Database, worker: Background) -> None:
    lock_writes(db)
    profile = _get(db, id)
    if profile.is_default:
        raise ApiError(
            409, "default_profile", "This is the default profile. Make another one the default first."
        )
    picked = MediaFile.pinned_profile_id == id
    folders = select(ProfileAssignment.id).where(ProfileAssignment.profile_id == id)
    files = select(MediaFile.id).where(picked, MediaFile.missing_since.is_(None))
    if db.scalar(select(folders.exists() | files.exists())):
        raise ApiError(409, "profile_assigned", "This profile is still chosen for a folder or a title.")
    # Before the delete, which empties the column that says which files had it.
    mark_stale(db, profile_id=id)
    db.execute(update(MediaFile).where(picked).values(pinned_profile_id=None, coverage_stale=True))
    _record(db, profile, kind=EventKind.PROFILE_DELETED)
    db.execute(delete(Profile).where(Profile.id == id))
    db.commit()
    worker.wake()


@router.post("/profiles/{id}/preview")
def preview_profile(id: Id, body: PreviewBody, db: Snapshot) -> PreviewItem:
    """What saving this policy would change. Nothing is stored."""
    policy = _policy(body)
    _get(db, id)
    if body.title_id is not None and db.get(MediaTitle, body.title_id) is None:
        raise not_found("title")
    impact = preview(db, id, policy)
    return PreviewItem(
        now=_by_language(impact.now),
        after=_by_language(impact.after),
        title=None
        if body.title_id is None
        else [
            TitlePreview.of(
                Tally.of(found.counts),
                language=found.rule.language,
                required=found.rule.required,
                status=found.only and found.only.status,
                reason=found.only and found.only.reason,
                choice=found.only and found.only.choice,
            )
            for found in preview_title(db, body.title_id, policy)
        ],
    )


@router.put("/profiles/{id}/folders")
def change_folders(id: Id, body: FoldersChange, db: Database, worker: Background) -> ProfileItem:
    """All folders of the profile. They are not looked for on the disk, which may be away."""
    wanted = {(each.root_id, _below_root(each.folder)) for each in body.folders}
    profile = _to_change(db, id, body.version)
    roots = dict(db.execute(select(Root.id, Root.name)).all())
    if any(root not in roots for root, _ in wanted):
        raise ApiError(
            422, "root_not_found", "One of these folders is in a library folder that does not exist."
        )
    columns = (ProfileAssignment.root_id, ProfileAssignment.folder, ProfileAssignment.profile_id)
    assigned = {(root, folder): owner for root, folder, owner in db.execute(select(*columns))}
    for place in sorted(wanted):
        if (owner := assigned.get(place, id)) != id:
            name = db.get_one(Profile, owner).name
            raise ApiError(409, "folder_taken", f"The profile {name} has one of these folders already.")
    before = {place for place, owner in assigned.items() if owner == id}
    added, removed = sorted(wanted - before), sorted(before - wanted)
    if removed:
        these = tuple_(ProfileAssignment.root_id, ProfileAssignment.folder).in_(removed)
        db.execute(delete(ProfileAssignment).where(these))
    db.add_all(ProfileAssignment(root_id=root, folder=folder, profile_id=id) for root, folder in added)
    for root in {root for root, _ in (*added, *removed)}:
        mark_stale(db, root_id=root)
    profile.version += 1
    if added or removed:

        def named(places: Iterable[_Place]) -> list[dict[str, object]]:
            return [{"root_id": root, "root": roots[root], "folder": folder} for root, folder in places]

        _record(
            db, profile, kind=EventKind.PROFILE_FOLDERS_CHANGED, added=named(added), removed=named(removed)
        )
    return _saved(db, profile, worker)


def _get(db: Session, id: int) -> Profile:
    profile = db.get(Profile, id)
    if profile is None:
        raise not_found("profile")
    return profile


def _to_change(db: Session, id: int, version: int) -> Profile:
    lock_writes(db)
    profile = _get(db, id)
    if profile.version != version:
        raise ApiError(409, "profile_changed", "Somebody else changed this profile. Load it again.")
    return profile


def _refuse_taken(db: Session, name: str, *, but: int | None = None) -> None:
    for id, other in db.execute(select(Profile.id, Profile.name)):
        if id != but and same_name(other) == same_name(name):
            raise ApiError(409, "name_taken", "Another profile has this name.")


def _policy(body: PolicyBody) -> Policy:
    try:
        rules = tuple(
            Rule(rule.language, tuple(dict.fromkeys(rule.choices)), rule.required, rule.unless_audio)
            for rule in body.rules
        )
        return Policy(rules, body.count_text, body.count_picture, body.hearing_impaired)
    except PolicyError as error:
        raise ApiError(422, error.code, f"{error}.") from None


def _below_root(folder: str) -> str:
    """As assignments are stored: the path without a slash at either end, and "" for the root."""
    path = PurePosixPath(folder)
    if path.is_absolute() or ".." in path.parts or "\0" in folder:
        raise ApiError(422, "folder_outside", "Enter a folder as its path below the library folder.")
    return "" if path == PurePosixPath() else str(path)


def _differences(before: Policy, after: Policy) -> dict[str, object]:
    old, new = ({rule.language: rule for rule in policy.rules} for policy in (before, after))
    kept = [language for language in new if language in old]
    found: dict[str, object] = {
        "languages_added": [language for language in new if language not in old],
        "languages_removed": [language for language in old if language not in new],
        "languages_changed": [language for language in kept if new[language] != old[language]],
        "order": list(new) if kept != [language for language in old if language in new] else [],
        "options": {
            name: getattr(after, name) for name in _OPTIONS if getattr(after, name) != getattr(before, name)
        },
    }
    return {name: value for name, value in found.items() if value}


def _record(db: Session, profile: Profile, *, kind: EventKind, **detail: object) -> None:
    about = {"type": "profile", "profile_id": profile.id, "name": profile.name}
    db.add(Event(at=datetime.now(UTC), kind=kind, actor=Actor.OWNER, detail=about | detail))


def _saved(db: Session, profile: Profile, worker: Background) -> ProfileItem:
    db.flush()
    [item] = _items(db, [profile])
    db.commit()
    worker.wake()
    return item


def _by_language(counts: Mapping[str, Mapping[CoverageStatus, int]]) -> list[LanguageCounts]:
    return [LanguageCounts.of(Tally.of(found), language=language) for language, found in counts.items()]


def _items(db: Session, profiles: Collection[Profile]) -> list[ProfileItem]:
    ids = [profile.id for profile in profiles]
    rules = defaultdict(list)
    in_order = select(ProfileRule).where(ProfileRule.profile_id.in_(ids)).order_by(ProfileRule.position)
    for rule in db.scalars(in_order):
        rules[rule.profile_id].append(RuleItem.model_validate(rule, from_attributes=True))
    folders = defaultdict(list)
    columns = (ProfileAssignment.profile_id, ProfileAssignment.root_id, ProfileAssignment.folder)
    assigned = select(*columns, _present_below()).where(ProfileAssignment.profile_id.in_(ids))
    for profile_id, root_id, folder, videos in db.execute(assigned.order_by(*columns)):
        folders[profile_id].append(AssignedFolder(root_id=root_id, folder=folder, videos=videos))
    titles = (
        select(MediaFile.profile_id, MediaTitle.kind, func.count(MediaTitle.id.distinct()))
        .join(MediaFileTitle, MediaFileTitle.media_file_id == MediaFile.id)
        .join(MediaTitle, MediaTitle.id == MediaFileTitle.title_id)
        .where(MediaFile.profile_id.in_(ids), MediaFile.missing_since.is_(None))
        .group_by(MediaFile.profile_id, MediaTitle.kind)
    )
    used = {(profile_id, kind): count for profile_id, kind, count in db.execute(titles)}
    return [
        ProfileItem(
            id=profile.id,
            name=profile.name,
            version=profile.version,
            is_default=profile.is_default,
            count_text=profile.count_text,
            count_picture=profile.count_picture,
            hearing_impaired=profile.hearing_impaired,
            rules=rules[profile.id],
            folders=folders[profile.id],
            movies=used.get((profile.id, MediaKind.MOVIE), 0),
            series=used.get((profile.id, MediaKind.SERIES), 0),
        )
        for profile in profiles
    ]


def _present_below() -> ColumnElement[int]:
    """How many present videos are below the folder of an assignment."""
    folder = ProfileAssignment.folder
    of_root = select(func.count(MediaFile.id)).where(
        MediaFile.root_id == ProfileAssignment.root_id, MediaFile.missing_since.is_(None)
    )
    # A range can use the index. "0" is the character after "/". Joining bytes gives text in SQLite, which
    # would come before all bytes.
    begin, end = (cast(folder.concat(mark), LargeBinary) for mark in ("/", "0"))
    below = of_root.where(MediaFile.raw_path > begin, MediaFile.raw_path < end)
    return case(
        (folder == "", of_root.correlate(ProfileAssignment).scalar_subquery()),
        else_=below.correlate(ProfileAssignment).scalar_subquery(),
    )
