# Simone's server. `docker compose up` builds and starts it (see docker-compose.yml).
FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.11.25 /uv /bin/

# Use the image's own Python, keep no download caches, compile the code now so the server starts
# faster, and show log lines straight away.
ENV UV_PYTHON_DOWNLOADS=never UV_NO_CACHE=1 UV_COMPILE_BYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

# What making videos needs: Node (HyperFrames, which draws the video, runs on it), Chromium (what
# HyperFrames draws with; it has no Chrome of its own for ARM Linux) and FFmpeg (sound and video).
COPY --from=node:24-bookworm-slim /usr/local/bin/node /usr/local/bin/
COPY --from=node:24-bookworm-slim /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && apt-get update \
    && apt-get install --yes --no-install-recommends chromium ffmpeg \
    && rm -rf /var/lib/apt/lists/*
# Posting to Instagram: cloudflared opens the temporary link Instagram downloads the video from.
COPY --from=cloudflare/cloudflared:2026.12.2 /usr/local/bin/cloudflared /usr/local/bin/
ENV HYPERFRAMES_BROWSER_PATH=/usr/bin/chromium HYPERFRAMES_NO_TELEMETRY=1

# An ordinary user, who can only write to its own home and /data (finished videos and working
# files). HyperFrames is downloaded now, as that user, so the first video doesn't wait for it.
# Keep its version the same as HYPERFRAMES_VERSION in src/core/config.py (a test checks).
RUN useradd --create-home simone && mkdir /data && chown simone:simone /data
USER simone
RUN npx --yes hyperframes@0.9.58 --version
USER root

# The packages first: they change rarely, so a code change doesn't install them again.
# (README.md is here because pyproject.toml names it.)
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# Simone's own code runs from /app/src instead of being copied elsewhere, so it finds prompts/
# next to src/.
COPY alembic.ini ./
COPY src ./src
COPY migrations ./migrations
COPY prompts ./prompts
RUN uv sync --frozen --no-dev

USER simone
ENV PATH="/app/.venv/bin:$PATH"

# If the database can't be brought up to date, the server doesn't start. `exec` makes the server
# replace the shell, so Docker's stop signal reaches it.
CMD ["sh", "-c", "alembic upgrade head && exec simone"]
