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

Simone can turn a board brief's script into a 60-second vertical video in the editorial card
look: Opus plans a stack of cards (headline, words and a picture each) timed to the voice. Each
photo card tries, in order, a real Wikimedia Commons video, an AI video clip (Veo 3.1 Lite), a
real Commons photo, then an AI image (Seedream). Real named people, places and borders never get
AI pictures, and Opus checks every picture before a card shows it.

**Tools it needs** (checked every time, with how to fix anything missing):

| Tool | Install |
|---|---|
| Node 22 or newer, with `npx` | `brew install node` (or `nvm install 22`) |
| FFmpeg and FFprobe | `brew install ffmpeg` |
| HyperFrames' Chrome | `npx --yes hyperframes@0.9.58 browser ensure` |

HyperFrames itself is never installed: it runs through `npx` at the pinned version, with its
telemetry turned off. Renders need the network (npm on first use, and GSAP's CDN).

**Make a video** with the **Make video** button on a Script ready card. The card shows each
step, and moves to **Video ready** when it's done. Videos are made one at a time; the others
wait their turn. From the terminal, with the server running:

```sh
uv run make_video <brief_id>
```

It asks the server for the video and prints each step until it's ready or failed. Videos go to
the video library, `~/Library/Application Support/Simone/videos/<YYYY-MM-DD> <topic>/`, as
`<topic>.mp4` and `credits.txt` (not Downloads: macOS can stop the server reading files there). If one
fails, the card names the step and why; **Retry (allows $4 more)** continues where it stopped,
without redoing saved work (voice, plan, pictures). **Stop** on a waiting or making card stops it ("Video stopped");
a video being made finishes its current paid call first. A finished video opens in the card's
panel with its cost, credits, the script, **Download** and **Show in folder**. A video never spends past
its limit, and gives up after an hour.

Optional settings in `.env`: `SIMONE_VIDEOS_DIR` (where videos are saved),
`SIMONE_VIDEO_WORK_DIR` (each video's working folder, default
`~/Library/Application Support/Simone/video-work`), `SIMONE_VIDEO_COST_LIMIT_USD` (what each
try may spend, default 3) and `SIMONE_RENDER_TIME_LIMIT_SECONDS` (default 900).

## Quality gates

```sh
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
```
