import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from importlib.metadata import version
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from submon.api import auth
from submon.api.errors import ApiError, error_response, handle_error
from submon.api.routes import (
    activity,
    batches,
    clips,
    downloads,
    overview,
    profiles,
    progress,
    providers,
    review,
    roots,
    scans,
    servers,
    settings,
    sign_in,
    titles,
)
from submon.api.schemas import ErrorBody
from submon.api.service import API, Files, Service
from submon.config import Config, ConfigError
from submon.library.folders import Looks
from submon.providers.sites import SITES, Site
from submon.servers.plex_account import PlexHosts

_OPEN = {
    ("GET", f"{API}/session"),
    ("POST", f"{API}/setup"),
    ("POST", f"{API}/login"),
    ("POST", f"{API}/logout"),
}
"""All other addresses below `API` need a session, also those of routes that are added later."""

_PLEX = PlexHosts()
_LARGEST_REQUEST = 1_000_000
_UNCHANGING = {"GET", "HEAD", "OPTIONS"}
_ORIGIN = re.compile(rf"(https?)://{auth.HOST}", re.IGNORECASE)
_DEFAULT_PORTS = {"http": 80, "https": 443}
_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


def create_app(
    config: Config,
    *,
    files: Files | None = None,
    worker: bool = True,
    plex: PlexHosts = _PLEX,
    sites: Sequence[Site] = SITES,
) -> FastAPI:
    """Without `files`, no folder can be opened for writing.

    `worker=False` is for tests: the worker is there, but does nothing by itself. So are another `plex`
    and other `sites`, which stand for the real ones.
    """
    service = Service(config, worker=worker, files=files, sites=sites)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        service.start()
        yield
        app.state.sign_ins.end_all()
        await run_in_threadpool(service.stop)

    app = FastAPI(
        title="SubMon",
        version=version("submon"),
        lifespan=lifespan,
        openapi_url=None,
        redirect_slashes=False,
        responses={"default": {"model": ErrorBody}},
        exception_handlers={HTTPException: handle_error, RequestValidationError: handle_error},
    )
    app.state.service = service
    app.state.attempts = auth.Attempts()
    app.state.media = config.media
    app.state.artwork = config.artwork
    app.state.looks = Looks()
    app.state.sign_ins = sign_in.SignIns(plex)
    app.add_middleware(_Gate, service=service)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz() -> dict[str, str]:
        service.check_ready()
        return {"status": "ok"}

    for routes in (
        *(auth, servers, sign_in, roots, scans, progress, settings),
        *(titles, profiles, overview, activity, review, providers, downloads, batches, clips),
    ):
        app.include_router(routes.router, prefix=API)
    _add_web(app, config)
    return app


def _add_web(app: FastAPI, config: Config) -> None:
    if config.web is None:

        @app.get("/", include_in_schema=False)
        async def no_web() -> PlainTextResponse:
            text = "The web pages of SubMon are not installed. SUBMON_WEB names the folder that has them.\n"
            return PlainTextResponse(text, 404)

        return
    if not (config.web / "index.html").is_file():
        raise ConfigError(f"submon: SUBMON_WEB has no index.html: {config.web}")
    web = APIRouter(dependencies=[Depends(_not_for_the_api)])
    web.frontend("/", directory=config.web, fallback="index.html", check_dir=True)
    app.include_router(web)


async def _not_for_the_api(request: Request) -> None:
    path: str = request.scope["path"]
    if path == "/api" or path.startswith("/api/"):
        raise HTTPException(404)


class _Gate:
    """Everything that must hold for all requests, whatever their route declares."""

    def __init__(self, app: ASGIApp, service: Service) -> None:
        self._app = app
        self._service = service

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            return await self._app(scope, receive, send)
        if scope["type"] != "http":
            # Nothing below would check a WebSocket.
            return await WebSocketClose()(scope, receive, send)
        request = Request(scope)
        request.state.correlation_id = uuid4().hex
        answering = False

        async def answer(message: Message) -> None:
            nonlocal answering
            if message["type"] == "http.response.start":
                answering = True
                _add_headers(scope["path"], message)
            await send(message)

        try:
            await self._admit(request)
            await self._app(scope, _limited(request.headers, receive), answer)
        except Exception as error:
            if answering:
                raise
            await error_response(request, error)(scope, receive, answer)

    async def _admit(self, request: Request) -> None:
        if request.method not in _UNCHANGING and not _is_from_here(request.headers):
            raise ApiError(403, "wrong_origin", "This request does not come from a page of SubMon.")
        path: str = request.scope["path"]
        if path != API and not path.startswith(f"{API}/"):
            return
        self._service.check_ready()
        if (request.method, path) in _OPEN:
            return
        if not await run_in_threadpool(self._is_signed_in, request.cookies.get(auth.COOKIE)):
            raise auth.signed_out()

    def _is_signed_in(self, token: str | None) -> bool:
        with self._service.sessions() as db:
            return auth.is_signed_in(db, token)


def _is_from_here(headers: Headers) -> bool:
    origins, hosts = headers.getlist("origin"), headers.getlist("host")
    if len(origins) != 1 or len(hosts) != 1:
        return False
    origin, host = _ORIGIN.fullmatch(origins[0]), auth.HOST_HEADER.fullmatch(hosts[0])
    if not origin or not host:
        return False
    # The browser leaves out the port that its scheme implies, which a proxy may hide from SubMon.
    default = _DEFAULT_PORTS[origin[1].lower()]
    return (origin[2].lower(), int(origin[3] or default)) == (host[1].lower(), int(host[2] or default))


def _limited(headers: Headers, receive: Receive) -> Receive:
    """Starlette's own limit answers in plain text."""
    too_large = ApiError(413, "too_large", "The request is too large.")
    declared = headers.get("content-length", "")
    if declared.isdecimal() and int(declared) > _LARGEST_REQUEST:
        raise too_large
    size = 0

    async def limited() -> Message:
        nonlocal size
        message = await receive()
        size += len(message.get("body", b""))
        if size > _LARGEST_REQUEST:
            raise too_large
        return message

    return limited


def _add_headers(path: str, message: Message) -> None:
    headers = MutableHeaders(scope=message)
    headers.update(_HEADERS)
    status = message["status"]
    if status == 304:
        # It would change how long the browser keeps what it has.
        return
    if status >= 400 or path.startswith("/api/") or path in ("/healthz", "/readyz"):
        kept = "no-store"
    elif path.startswith("/assets/") and not headers.get("content-type", "").startswith("text/html"):
        # The build puts a hash of the content into these names.
        kept = "public, max-age=31536000, immutable"
    else:
        kept = "no-cache"
    headers.setdefault("Cache-Control", kept)
