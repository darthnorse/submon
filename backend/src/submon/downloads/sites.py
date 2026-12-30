"""All subtitle sites that are switched on, as if they were one."""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from submon.db.models import Provider
from submon.downloads.accounts import Account, Asker, Mark, RefusalCode, Refused, problem_of, wait_after
from submon.providers.base import Candidate, FailureKind, ProviderFailure, Quota, VideoQuery
from submon.providers.sites import SITES, Site

type HoldCode = Literal["rate_limit", "transient", "reserve"]

_WILL_PASS = (FailureKind.TRANSIENT, FailureKind.RATE_LIMIT)


@dataclass(frozen=True)
class Said:
    """How one site answered a search."""

    quota: Quota | None = None
    problem: FailureKind | RefusalCode | None = None
    retry_at: datetime | None = None

    @property
    def is_missing(self) -> bool:
        """It may still have something. One that refused the account says nothing until that is changed."""
        return self.problem in _WILL_PASS


@dataclass(frozen=True)
class Answers:
    found: list[Candidate] = field(default_factory=list)
    said: dict[str, Said] = field(default_factory=dict)
    """By site. One that cannot look for the language or the video is not among them."""

    @property
    def missing(self) -> list[Said]:
        return [said for said in self.said.values() if said.is_missing]

    @property
    def has_failed(self) -> bool:
        """Whether a site could not answer, and would not the next time either."""
        return any(said.problem is FailureKind.PERMANENT for said in self.said.values())


@dataclass(frozen=True)
class Hold:
    """Why no site can be used now."""

    code: HoldCode
    seconds: float


class Sites:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        app_keys: Mapping[str, str | None],
        sites: Sequence[Site] = SITES,
    ) -> None:
        self._sessions = sessions
        self._accounts = {site.id: Account(site, sessions, app_keys.get(site.id)) for site in sites}

    def __iter__(self) -> Iterator[Account]:
        return iter(self._accounts.values())

    def account(self, id: str) -> Account:
        """Raises KeyError."""
        return self._accounts[id]

    def name_of(self, id: str) -> str:
        """Also of one that this SubMon no longer knows."""
        return self._accounts[id].site.name if id in self._accounts else id

    def on(self) -> list[Account]:
        with self._sessions() as db:
            on = set(db.scalars(select(Provider.site).where(Provider.is_on)))
        return [account for id, account in self._accounts.items() if id in on]

    def search(self, video: VideoQuery, languages: frozenset[str], *, asker: Asker = "owner") -> Answers:
        """Raises Refused when no site can be asked, and ProviderFailure when none answered."""
        on = self.on()
        if not on:
            raise Refused("no_account", "Switch on a subtitle site in the settings first.")
        asked = [account for account in on if video.kind in account.site.media]
        outcomes = _side_by_side(
            [lambda account=account: _ask(account, video, languages, asker) for account in asked]
        )
        is_removed = False
        found: list[Candidate] = []
        said: dict[str, Said] = {}
        problems: list[Refused | ProviderFailure] = []
        for account, outcome in zip(asked, outcomes, strict=True):
            if isinstance(outcome, Refused) and outcome.code == "no_account":
                is_removed = True
            elif isinstance(outcome, Refused):
                said[account.site.id] = Said(problem=outcome.code)
                problems.append(outcome)
            elif isinstance(outcome, ProviderFailure):
                said[account.site.id] = _failed(outcome)
                problems.append(outcome)
            elif outcome is not None:
                found += outcome[0]
                said[account.site.id] = Said(quota=outcome[1])
        if not said and is_removed:
            raise Refused("no_account", "The subtitle site was switched off during the search.")
        if not said:
            raise Refused(
                "language_not_offered", "No subtitle site can look for this language and this video."
            )
        if len(problems) == len(said):
            raise min(problems, key=_hopelessness)
        return Answers(found, said)

    def fetch(self, candidate: Candidate, *, within: float, asker: Asker = "owner") -> bytes:
        if candidate.provider not in self._accounts:
            raise Refused("no_account", "This SubMon does not know the site of this subtitle.")
        return self._accounts[candidate.provider].fetch(candidate, within=within, asker=asker)

    def wait_for_download(self, id: str) -> float:
        return self._accounts[id].wait_for_download() if id in self._accounts else 0.0

    def busy(self) -> list[str]:
        """The sites that want no download now."""
        return [id for id, account in self._accounts.items() if account.wait_for_download()]

    def waits(self, asker: Asker, mark: Mark | None = None) -> dict[str, Hold | None]:
        """For each site that can be used, what a batch has to wait for there. Raises Refused or
        ProviderFailure when a site had to be asked for that, refused the account and was the last."""
        waits: dict[str, Hold | None] = {}
        problem: Refused | ProviderFailure | None = None
        for account in self._usable():
            seconds, why = account.wait_for_batch(asker)
            code = _hold_code(why)
            if not seconds and mark:
                try:
                    seconds, code = account.wait_for_reserve(mark), "reserve"
                except (Refused, ProviderFailure) as error:
                    problem = problem or error
                    if isinstance(error, Refused) or error.kind is FailureKind.AUTH:
                        continue
                    seconds, code = wait_after(error), _hold_code(error.kind)
            waits[account.site.id] = Hold(code, seconds) if seconds else None
        if problem and not waits:
            raise problem
        return waits

    def hold(self, asker: Asker) -> Hold | None:
        """None when a site is free, and also when there is none to wait for."""
        return soonest(self.waits(asker).values())

    def room(self) -> dict[str, float]:
        return {id: account.room() for id, account in self._accounts.items()}

    def _usable(self) -> list[Account]:
        with self._sessions() as db:
            rows = {row.site: row for row in db.scalars(select(Provider).where(Provider.is_on))}
        return [
            account
            for id, account in self._accounts.items()
            if id in rows and not account.lacks_app_key and problem_of(rows[id], account.site) is None
        ]


def _hold_code(why: FailureKind) -> HoldCode:
    return "rate_limit" if why is FailureKind.RATE_LIMIT else "transient"


def soonest(holds: Iterable[Hold | None]) -> Hold | None:
    """None when one of them is free, or there are none."""
    waiting: list[Hold] = []
    for hold in holds:
        if hold is None:
            return None
        waiting.append(hold)
    return min(waiting, key=lambda hold: hold.seconds, default=None)


type _Outcome = tuple[list[Candidate], Quota | None] | Refused | ProviderFailure | None


def _ask(account: Account, video: VideoQuery, languages: frozenset[str], asker: Asker) -> _Outcome:
    if asker != "owner":
        # A site that did not answer is not asked again for each of many gaps.
        seconds, why = account.wait_for_batch(asker)
        if seconds and why is FailureKind.TRANSIENT:
            return ProviderFailure(why, "did not answer a moment ago", retry_after=seconds)
    try:
        return account.search(video, languages, asker=asker)
    except (Refused, ProviderFailure) as problem:
        return problem


def _side_by_side(asks: Sequence[Callable[[], _Outcome]]) -> list[_Outcome]:
    if len(asks) < 2:
        return [ask() for ask in asks]
    with ThreadPoolExecutor(len(asks), "subtitle-site") as pool:
        return [each.result() for each in [pool.submit(ask) for ask in asks]]


def _failed(failure: ProviderFailure) -> Said:
    return Said(problem=failure.kind, retry_at=datetime.now(UTC) + timedelta(seconds=wait_after(failure)))


def _hopelessness(problem: Refused | ProviderFailure) -> tuple[bool, float]:
    """The one to tell is the one that waiting helps against, the soonest first."""
    if isinstance(problem, Refused):
        return True, 0.0
    return problem.kind not in _WILL_PASS, wait_after(problem)
