import math
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from submon.api.errors import ApiError, not_found
from submon.api.schemas import AllowanceItem, ProviderBody, ProviderItem, ProviderList
from submon.api.service import Database, Service
from submon.downloads.accounts import Account, RefusalCode, Refused, problem_of, stored, wait_after
from submon.downloads.sites import Sites
from submon.providers.base import FailureKind, ProviderFailure
from submon.providers.sites import Credentials, Site

MOST_AT_ONCE = 2
"""Only one is served at a time, and the others should not hold a thread meanwhile."""
_STATUS: dict[RefusalCode, int] = {"unknown_file": 404, "search_again": 410}
_FAILURES = {
    FailureKind.RATE_LIMIT: "{} allows no more requests for now.",
    FailureKind.AUTH: "{} refused {sent}.",
    FailureKind.TRANSIENT: "{} did not answer as it should. Try again in a moment.",
    FailureKind.PERMANENT: "{} gave an answer that SubMon cannot use.",
}

router = APIRouter()


def _sites(request: Request) -> Iterator[Sites]:
    service: Service = request.app.state.service
    yield service.sites


def _account(id: str, sites: Annotated[Sites, Depends(_sites)]) -> Account:
    try:
        return sites.account(id)
    except KeyError:
        raise not_found("provider") from None


def _asked(account: Annotated[Account, Depends(_account)]) -> Iterator[Account]:
    yield account


All = Annotated[Sites, Depends(_sites)]
Known = Annotated[Account, Depends(_account)]
Asking = Annotated[Account, Depends(_asked, scope="function", max_concurrency=MOST_AT_ONCE)]


@contextmanager
def explained(sent: str = "what SubMon signed in with") -> Iterator[None]:
    """What SubMon refused and what the provider did not do, for the owner."""
    try:
        yield
    except Refused as refused:
        raise ApiError(_STATUS.get(refused.code, 409), refused.code, str(refused)) from None
    except ProviderFailure as failure:
        raise _failed(failure, sent) from None


def _failed(failure: ProviderFailure, sent: str) -> ApiError:
    message = _FAILURES[failure.kind].format(failure.site or "The subtitle site", sent=sent)
    if failure.kind is not FailureKind.RATE_LIMIT:
        return ApiError(424, failure.kind, message, retryable=failure.kind is FailureKind.TRANSIENT)
    wait = math.ceil(wait_after(failure))
    retry_at = datetime.now(UTC) + timedelta(seconds=wait)
    headers = {"Retry-After": str(wait)}
    return ApiError(424, failure.kind, message, retryable=True, headers=headers, retry_at=retry_at)


@router.get("/providers")
def list_providers(db: Database, sites: All) -> ProviderList:
    return ProviderList(items=[_item(db, account) for account in sites])


@router.put("/providers/{id}")
def store_provider(body: ProviderBody, account: Asking, request: Request) -> ProviderItem:
    """Switches the site on, once it accepted what it needs."""
    credentials = _credentials(body, account.site)
    service: Service = request.app.state.service
    with service.sessions() as db:
        row = stored(db, account.site)
        was_on = row is not None and row.is_on
    with explained(_SENT[account.site.needs]):
        account.store(credentials)
    if service.has_downloads:
        service.downloads.batches.go_on(has_new_site=not was_on)
    with service.sessions() as db:
        return _item(db, account)


@router.get("/providers/{id}/allowance")
def get_allowance(account: Asking) -> AllowanceItem:
    """Asks the provider, unless it said so with the last download."""
    with explained():
        quota = account.allowance()
    return AllowanceItem(
        left=quota.remaining if quota else None,
        limit=quota.limit if quota else None,
        resets_at=quota.resets_at if quota else None,
    )


@router.post("/providers/{id}/on")
def switch_provider_on(account: Known, request: Request) -> ProviderItem:
    """With the account or key that is stored. The site is not asked."""
    with explained():
        account.switch_on()
    service: Service = request.app.state.service
    if service.has_downloads:
        service.downloads.batches.go_on(has_new_site=True)
    with service.sessions() as db:
        return _item(db, account)


@router.post("/providers/{id}/off")
def switch_provider_off(account: Known, request: Request) -> ProviderItem:
    """Keeps the account or key."""
    account.switch_off()
    service: Service = request.app.state.service
    if service.has_downloads:
        service.downloads.leave(account.site.id)
    with service.sessions() as db:
        return _item(db, account)


@router.delete("/providers/{id}")
def remove_provider(account: Known, request: Request) -> ProviderItem:
    """Switches the site off, and forgets its account or key."""
    account.remove()
    service: Service = request.app.state.service
    if service.has_downloads:
        service.downloads.leave(account.site.id)
    with service.sessions() as db:
        return _item(db, account)


def _credentials(body: ProviderBody, site: Site) -> Credentials:
    secret = body.secret.get_secret_value() if body.secret else None
    if site.needs == "nothing":
        return Credentials()
    if site.needs == "key":
        # A key is pasted, often with a space.
        secret = (secret or "").strip()
    if not secret or (site.needs == "account" and not body.user_name):
        raise ApiError(422, "invalid_request", f"{site.name} needs {_NEEDS[site.needs]}.")
    if site.needs == "key":
        return Credentials(secret=secret)
    return Credentials(body.user_name, secret, {"vip": True} if body.vip else {})


_NEEDS = {"account": "a user name and a password", "key": "a key"}
_SENT = {
    "account": "the user name, the password or the key of this SubMon",
    "key": "the key",
    "nothing": "what SubMon asked",
}


def _item(db: Session, account: Account) -> ProviderItem:
    site, row = account.site, stored(db, account.site)
    is_on = row is not None and row.is_on
    problem = problem_of(row, site) if row and is_on else None
    return ProviderItem.model_validate(
        {
            **{name: getattr(site, name) for name in ("id", "name", "address", "needs", "limit")},
            "media": sorted(site.media, reverse=True),
            "is_on": is_on,
            "is_stored": row is not None and site.needs != "nothing",
            "problem": "no_app_key" if account.lacks_app_key else problem,
            "user_name": row.user_name if row else None,
            "vip": bool(row and row.options.get("vip")),
        }
    )
