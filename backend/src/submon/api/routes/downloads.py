from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from submon.api.routes.providers import MOST_AT_ONCE, explained
from submon.api.schemas import FoundItem, Id, SearchBody, SearchItem
from submon.api.service import Service
from submon.downloads.search import Found, Results

router = APIRouter()


def _results(request: Request) -> Iterator[Results]:
    service: Service = request.app.state.service
    yield service.results


Searching = Annotated[Results, Depends(_results, scope="function", max_concurrency=MOST_AT_ONCE)]


@router.post("/files/{id}/searches", status_code=201)
def search_for_file(id: Id, body: SearchBody, results: Searching) -> SearchItem:
    with explained():
        search = results.search(id, body.language)
    return SearchItem(
        id=search.id,
        expires_at=search.expires_at,
        downloads_left=search.quota.remaining if search.quota else None,
        items=[_item(found) for found in search.found],
    )


def _item(found: Found) -> FoundItem:
    candidate = found.candidate
    return FoundItem(
        id=candidate.id,
        release=found.release,
        fit=found.fit,
        title_only=found.title_only,
        language=found.language,
        language_name=found.language_name,
        apart=found.apart,
        hearing_impaired=candidate.hearing_impaired,
        forced=candidate.forced,
        machine_translated=candidate.machine_translated,
    )
