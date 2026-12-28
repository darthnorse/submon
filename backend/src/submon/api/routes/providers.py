import math
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from submon.api.errors import ApiError
from submon.api.schemas import AllowanceItem, ProviderBody, ProviderItem
from submon.api.service import Database, Service
from submon.downloads.accounts import Accounts, RefusalCode, Refused, problem_of, stored_account, wait_after
from submon.providers.base import FailureKind, ProviderFailure

MOST_AT_ONCE = 2
"""Only one is served at a time, and the others should not hold a thread meanwhile."""
_STATUS: dict[RefusalCode, int] = {"unknown_file": 404, "search_again": 410}
_FAILURES = {
    FailureKind.RATE_LIMIT: "OpenSubtitles.com allows no more requests for now.",
    FailureKind.AUTH: "OpenSubtitles.com refused the user name, the password or the key of this SubMon.",
    FailureKind.TRANSIENT: "OpenSubtitles.com did not answer as it should. Try again in a moment.",
    FailureKind.PERMANENT: "OpenSubtitles.com gave an answer that SubMon cannot use.",
}

router = APIRouter()


def _accounts(request: Request) -> Iterator[Accounts]:
    service: Service = request.app.state.service
    yield service.accounts


Known = Annotated[Accounts, Depends(_accounts)]
Asking = Annotated[Accounts, Depends(_accounts, scope="function", max_concurrency=MOST_AT_ONCE)]


@contextmanager
def explained() -> Iterator[None]:
    """What SubMon refused and what the provider did not do, for the owner."""
    try:
        yield
    except Refused as refused:
        raise ApiError(_STATUS.get(refused.code, 409), refused.code, str(refused)) from None
    except ProviderFailure as failure:
        raise _failed(failure) from None


def _failed(failure: ProviderFailure) -> ApiError:
    message = _FAILURES[failure.kind]
    if failure.kind is not FailureKind.RATE_LIMIT:
        return ApiError(424, failure.kind, message, retryable=failure.kind is FailureKind.TRANSIENT)
    wait = math.ceil(wait_after(failure))
    retry_at = datetime.now(UTC) + timedelta(seconds=wait)
    headers = {"Retry-After": str(wait)}
    return ApiError(424, failure.kind, message, retryable=True, headers=headers, retry_at=retry_at)


@router.get("/providers/opensubtitles")
def get_provider(db: Database, accounts: Known) -> ProviderItem:
    return _item(db, accounts)


@router.put("/providers/opensubtitles")
def store_account(body: ProviderBody, accounts: Asking, request: Request) -> ProviderItem:
    with explained():
        accounts.sign_in(body.user_name, body.password.get_secret_value(), vip=body.vip)
    service: Service = request.app.state.service
    if service.has_downloads:
        service.downloads.batches.go_on()
    with service.sessions() as db:
        return _item(db, accounts)


@router.get("/providers/opensubtitles/allowance")
def get_allowance(accounts: Asking) -> AllowanceItem:
    """Asks the provider, unless it said so with the last download."""
    with explained():
        quota = accounts.allowance()
    return AllowanceItem(
        left=quota.remaining if quota else None,
        limit=quota.limit if quota else None,
        resets_at=quota.resets_at if quota else None,
    )


@router.delete("/providers/opensubtitles", status_code=204)
def remove_account(accounts: Known) -> None:
    accounts.remove()


def _item(db: Session, accounts: Accounts) -> ProviderItem:
    account = stored_account(db)
    problem = problem_of(account) if account else None
    return ProviderItem(
        problem=problem if accounts.has_app_key else "no_app_key",
        user_name=account.user_name if account else None,
        vip=account.vip if account else False,
    )
