# To renew an image below, write its new tag and the digest that this prints for it:
#   docker buildx imagetools inspect python:3.14-slim-trixie
# Each digest also fixes npm or uv. Debian removes old packages from its servers, so FFmpeg has no fixed
# version: every build without a cache takes the newest of this Debian release, with its security updates.

FROM node:26.15.1-trixie-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY frontend/index.html frontend/vite.config.ts frontend/tsconfig.json ./
COPY frontend/public public
COPY frontend/src src
RUN npm run build && chmod -R a+rX dist

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS python

FROM python AS packages
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON=/usr/local/bin/python UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
WORKDIR /build
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY backend/src src
RUN uv sync --locked --no-dev --no-editable
COPY docker/health.py /app/
COPY LICENSE docker/licenses.* ./
RUN /app/.venv/bin/python licenses.py LICENSE /licenses && chmod -R a+rX /app /licenses
# SubMon's own key for OpenSubtitles.com, which only the published image has. Without the secret there is no file.
RUN --mount=type=secret,id=opensubtitles_key \
    if [ -s /run/secrets/opensubtitles_key ]; then \
        install -m 0444 /run/secrets/opensubtitles_key /app/opensubtitles.key; fi

FROM python AS app
LABEL org.opencontainers.image.title="SubMon" \
      org.opencontainers.image.source="https://github.com/darthnorse/submon"
COPY --from=packages /licenses /licenses
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir /licenses/ffmpeg /licenses/debian /licenses/web \
    && ffmpeg -version > /licenses/ffmpeg/version.txt \
    && dpkg-query -W -f 'https://snapshot.debian.org/package/${source:Package}/${source:Version}/\n' ffmpeg \
        > /licenses/ffmpeg/source.txt \
    && dpkg-query -W -f '${Package} ${Version}, source: ${source:Package} ${source:Version}\n' \
        > /licenses/debian/packages.txt \
    && ln -s /usr/share/doc /usr/share/common-licenses /licenses/debian/ \
    && ln -s /usr/local/lib/python3.14/LICENSE.txt /licenses/python.txt \
    && ln -s /app/web/licenses.md /app/web/font-license.txt /licenses/web/ \
    # A new volume takes this mode over, so that any --user can write to it.
    && mkdir -m 0777 /config
COPY --from=packages /app /app
COPY --from=web /web/dist /app/web
COPY --from=web /web/node_modules/vite/LICENSE.md /licenses/web/vite.md
# With --read-only, /dev/shm is the only folder for temporary files. It is small, so SQLite does not use it.
ENV PATH=/app/.venv/bin:$PATH SUBMON_WEB=/app/web TMPDIR=/dev/shm SQLITE_TMPDIR=/config \
    SUBMON_OPENSUBTITLES_KEY_FILE=/app/opensubtitles.key
USER 99:100
EXPOSE 8383
HEALTHCHECK --interval=60s --timeout=10s --start-period=5m --start-interval=2s CMD ["python", "/app/health.py"]
ENTRYPOINT ["submon"]
CMD ["serve"]
