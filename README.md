# Simone

Simone takes a topic and returns a research brief built only from quote-verified, sourced facts.
Every fact carries an exact quote that code has checked against its source page.
Design lives in [docs/specs](docs/specs); feature plans and briefs live in [docs/plans](docs/plans).

## Setup

1. Start Docker Desktop.
2. `docker compose up -d` (Postgres with pgvector on `127.0.0.1:5433`; creates `simone` and `simone_test`).
3. `uv sync`
4. `cp .env.example .env` and fill in your keys. Never commit `.env`.
5. `uv run alembic upgrade head` (creates the schema in `DATABASE_URL`).

## Run

```sh
uv run uvicorn simone.api.main:app          # standard uvicorn form
uv run uvicorn simone.api.main:app --reload # auto-reload while developing
uv run simone                                # same server, short form
```

Keep the default host (127.0.0.1); never pass `--host 0.0.0.0`.

The API listens on http://localhost:8000 (localhost only). Interactive docs: http://localhost:8000/docs

## Making videos

Simone can turn a board brief's script into a short vertical video: real Creative Commons
photos from Openverse (an AI picture, marked in the credits, only when no photo fits), a
narrated voice, and no text on screen.

**Tools it needs** (checked every time, with how to fix anything missing):

| Tool | Install |
|---|---|
| Node 22 or newer, with `npx` | `brew install node` (or `nvm install 22`) |
| FFmpeg and FFprobe | `brew install ffmpeg` |
| HyperFrames' Chrome | `npx --yes hyperframes@0.9.58 browser ensure` |

HyperFrames itself is never installed: it runs through `npx` at the pinned version, with its
telemetry turned off. Renders need the network (npm on first use, and GSAP's CDN).

**Make a video** from a brief whose script is ready (its id is on the board, or from `GET /briefs`):

```sh
uv run make_video <brief_id>
```

It prints each step as it goes, then the folder it saved to, what it cost and how long the
render took. Videos go to `~/Downloads/Simone Videos/<YYYY-MM-DD> <topic>/`, as `<topic>.mp4`
and `credits.txt`. If it fails, the message names the step and the file; run the same command
again and it picks up where it stopped. Ctrl+C stops it cleanly, and resumes the same way.

Optional settings in `.env`: `SIMONE_VIDEOS_DIR` (where videos are saved),
`SIMONE_VIDEO_WORK_DIR` (each video's working folder, default
`~/Library/Application Support/Simone/video-work`) and `SIMONE_RENDER_TIME_LIMIT_SECONDS`
(default 900).

## Quality gates

```sh
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
```
