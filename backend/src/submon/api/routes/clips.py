from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from submon.api.errors import not_found
from submon.api.schemas import ClipBody, ClipItem, ClipText, Id, TextLine
from submon.api.service import Service
from submon.watch.clips import Clip, Clips, UnknownClip

router = APIRouter()


def _clips(request: Request) -> Clips:
    service: Service = request.app.state.service
    return service.clips


Made = Annotated[Clips, Depends(_clips)]


@contextmanager
def _known(what: str) -> Iterator[None]:
    try:
        yield
    except UnknownClip:
        raise not_found(what) from None


@router.post("/files/{id}/clips", status_code=202)
def ask_for_clip(id: Id, body: ClipBody, clips: Made) -> ClipItem:
    """Gives the one there is, and the one before while that is still being made."""
    with _known("file"):
        return _item(clips.ask(id, body.place, body.number))


@router.get("/clips/{id}")
def get_clip(id: str, clips: Made) -> ClipItem:
    """One that waits is given up when nobody asks for it any more."""
    with _known("clip"):
        return _item(clips.get(id))


@router.get("/clips/{id}/video", response_class=FileResponse)
def get_clip_video(id: str, clips: Made) -> FileResponse:
    with _known("clip"):
        path = clips.file(id)
    # The browser may keep it, but not show it after the owner has logged out.
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "private, no-cache"})


def _item(clip: Clip) -> ClipItem:
    return ClipItem(
        id=clip.id,
        file_id=clip.file_id,
        place=clip.place,
        number=clip.number,
        places=list(clip.places),
        state=clip.state,
        start=clip.start,
        seconds=clip.seconds,
        has_speech=clip.has_speech,
        error=clip.problem,
        texts=None
        if clip.texts is None
        else [ClipText(track=track, lines=TextLine.all_of(lines)) for track, lines in clip.texts.items()],
        is_active=clip.is_active,
    )
