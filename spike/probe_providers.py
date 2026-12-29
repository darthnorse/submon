"""Ask each provider a few harmless questions about famous titles, and record what it really answers."""

import argparse
import contextlib
import io
import json
import re
import sys
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests
import urllib3

from submon.providers.base import FailureKind, MediaKind, ProviderAdapter, ProviderFailure, VideoQuery
from submon.providers.http import USER_AGENT
from submon.providers.subliminal_adapter import opensubtitles_com, subtis, subvault

HERE = Path(__file__).parent
CACHE = HERE / "cache" / "probe"
COUNTS = CACHE / "counts.json"
ENV = HERE.parent / "backend" / ".env"
FILM = VideoQuery(MediaKind.MOVIE, "The Matrix", "The.Matrix.1999.1080p.BluRay.x264.mkv", year=1999)
EPISODE = VideoQuery(
    MediaKind.EPISODE, "Breaking Bad", "Breaking.Bad.S01E01.1080p.BluRay.x264.mkv", season=1, episode=1
)
LIMITS = {
    "subvault": {"any": 5},
    "subtis": {"any": 5},
    "opensubtitles": {"search": 5, "download": 1, "other": 6},
    "subdl": {"search": 5, "download": 1},
}
# Login answers hold a token and account details, so only these fields of any account answer are kept.
ACCOUNT_FIELDS = {"allowed_downloads", "remaining_downloads", "level", "vip", "downloads_count"}


class Recorder:
    def __init__(self, provider: str, secrets: list[str]) -> None:
        self.provider = provider
        self.secrets = [secret for secret in secrets if secret]
        self.send = requests.adapters.HTTPAdapter.send

    def __call__(self, adapter: Any, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        self._count(self._kind(str(request.url)))
        started = time.monotonic()
        response = self.send(adapter, request, **kwargs)
        body = response.content
        address = self.clean(str(request.url))
        print(
            f"{request.method} {address} -> {response.status_code}, {len(body)} bytes, "
            f"{time.monotonic() - started:.1f} s, {response.headers.get('Content-Type')}"
        )
        for name, value in response.headers.items():
            if "limit" in name.lower() or name.lower() == "retry-after":
                print(f"  {name}: {value}")
        if urlsplit(address).path.endswith(("/login", "/infos/user")):
            data = response.json() if response.ok else {}
            account = data.get("user") or data.get("data") or {}
            text = json.dumps({key: account[key] for key in sorted(ACCOUNT_FIELDS & account.keys())})
        else:
            text = self.clean(body[:200_000].decode("utf-8", "replace"))
        _rewind(response, body)
        saved = CACHE / f"{self.provider}-{time.time_ns()}.txt"
        saved.write_text(f"{request.method} {address}\n{response.status_code}\n{text}")
        return response

    def clean(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, "[removed]")
        return re.sub(r"/download/[0-9A-F]{40,}", "/download/[removed]", text)

    def write(self, text: str) -> int:
        """Stand in for stdout, because SubDL repeats the API key inside its answers."""
        return sys.__stdout__.write(self.clean(text))

    def flush(self) -> None:
        sys.__stdout__.flush()

    def _kind(self, url: str) -> str:
        limits = LIMITS[self.provider]
        path = urlsplit(url).path
        if "any" in limits:
            return "any"
        if path.endswith("/subtitles"):
            return "search"
        if self.provider == "subdl" or path.endswith("/download"):
            return "download"
        return "other"

    def _count(self, kind: str) -> None:
        counts = json.loads(COUNTS.read_text()) if COUNTS.exists() else {}
        used = counts.setdefault(self.provider, {}).get(kind, 0)
        if used >= LIMITS[self.provider][kind]:
            raise SystemExit(f"{self.provider}: the limit of {used} {kind} requests is used up")
        counts[self.provider][kind] = used + 1
        COUNTS.write_text(json.dumps(counts, indent=2))


def _rewind(response: requests.Response, body: bytes) -> None:
    """Lets the adapter read the answer again from the start."""
    headers = {name: value for name, value in response.headers.items() if name.lower() != "content-encoding"}
    response.raw = urllib3.HTTPResponse(
        io.BytesIO(body), headers=headers, status=response.status_code, preload_content=False
    )


def credentials() -> dict[str, str]:
    if not ENV.exists():
        return {}
    pairs = (line.split("=", 1) for line in ENV.read_text().splitlines() if "=" in line and line[0] != "#")
    return {name.strip(): value.strip().strip("\"'") for name, value in pairs}


def show(adapter: ProviderAdapter, video: VideoQuery, languages: list[str], *, fetch: bool) -> None:
    first = None
    for language in languages:
        try:
            found = adapter.search(video, frozenset({language}), timeout=30)
        except ProviderFailure as failure:
            print(f"{language}: {failure.kind}: {failure}")
            if failure.kind is FailureKind.RATE_LIMIT:
                raise
            continue
        print(f"{language}: {len(found)} results")
        for candidate in found[:5]:
            print(f"  {candidate}")
        first = first or next(iter(found), None)
    if fetch and first:
        describe(adapter.fetch(first, timeout=30))


def describe(content: bytes) -> None:
    print(f"downloaded {len(content)} bytes, starts {content[:60]!r}")


def probe_opensubtitles(env: dict[str, str], *, spanish_regions: bool) -> None:
    adapter = opensubtitles_com(
        api_key=env["OPENSUBTITLES_API_KEY"],
        username=env["OPENSUBTITLES_USERNAME"],
        password=env["OPENSUBTITLES_PASSWORD"],
        vip=True,
    )
    if spanish_regions:
        show(adapter, FILM, ["es-419"], fetch=False)
        return
    headers = {"Api-Key": env["OPENSUBTITLES_API_KEY"], "User-Agent": USER_AGENT}
    answer = requests.get(
        "https://api.opensubtitles.com/api/v1/infos/languages",
        headers=headers,
        timeout=30,
        allow_redirects=False,
    ).json()
    wanted = ("es", "ea", "sp", "sv", "pt", "zh", "no", "nb", "nn")
    print([item for item in answer["data"] if item["language_code"].lower().startswith(wanted)])
    print("before:", adapter.quota())
    show(adapter, FILM, ["es", "sv"], fetch=True)
    print("after:", adapter.quota())


def probe_subdl(env: dict[str, str]) -> None:
    link = None
    for languages in ("ES", "SV"):
        params = {
            "api_key": env["SUBDL_API_KEY"],
            "film_name": FILM.title,
            "type": "movie",
            "year": "1999",
            "languages": languages,
            "subs_per_page": "30",
        }
        answer = requests.get(
            "https://api.subdl.com/api/v1/subtitles",
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=30,
        ).json()
        found = answer.get("subtitles", [])
        print(f"{languages}: {len(found)} results, fields {sorted(answer)}, error {answer.get('error')}")
        for item in found[:4]:
            print(f"  {item}")
        print("  codes:", sorted({str(item.get("language")) for item in found}))
        link = link or next((item["url"] for item in found), None)
    if link:
        content = requests.get(
            f"https://dl.subdl.com{link}", headers={"User-Agent": USER_AGENT}, timeout=30
        ).content
        describe(content)
        if zipfile.is_zipfile(io.BytesIO(content)):
            files = zipfile.ZipFile(io.BytesIO(content)).infolist()
            print([(entry.filename, entry.file_size) for entry in files])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", required=True, choices=LIMITS)
    parser.add_argument("--spanish-regions", action="store_true", help="OpenSubtitles.com only")
    options = parser.parse_args()
    provider = options.provider
    env = credentials()
    CACHE.mkdir(parents=True, exist_ok=True)
    recorder = Recorder(provider, list(env.values()))
    requests.adapters.HTTPAdapter.send = lambda adapter, request, **kwargs: recorder(
        adapter, request, **kwargs
    )
    with contextlib.redirect_stdout(recorder):
        try:
            if provider == "subvault":
                show(subvault(), EPISODE, ["es", "en", "sv"], fetch=True)
            elif provider == "subtis":
                show(subtis(), FILM, ["es"], fetch=True)
            elif provider == "subdl":
                probe_subdl(env)
            else:
                probe_opensubtitles(env, spanish_regions=options.spanish_regions)
        except (ProviderFailure, requests.RequestException) as error:
            print("failed:", error)


if __name__ == "__main__":
    main()
