# Simone

Simone takes a topic, researches it, writes a script and can turn it into a short video. Every fact
carries an exact quote that code has checked against its source page.

## Start it with Docker

You need [Docker](https://docs.docker.com/get-started/get-docker/) and two keys:

| Key | What it's for | Cost |
|---|---|---|
| [OpenRouter](https://openrouter.ai/settings/keys) | the AI models | paid: about $0.50 for one topic's research and script |
| [Exa](https://dashboard.exa.ai/api-keys) | searching the web | see their pricing |

1. `cp .env.example .env`, then fill in `OPENROUTER_API_KEY` and `EXA_API_KEY`. Never commit `.env`.
2. `docker compose up` (the first time takes a few minutes and about 3 GB of disk).
3. Open the board at http://localhost:5173, and add a topic. Research takes a few minutes, then the
   script is written by itself.

- `Ctrl+C` stops it; your topics are kept.
- After changing `.env` or a prompt in `prompts/`, stop it and run `docker compose up` again.
- After downloading new code, run `docker compose up --build`.
- If a port is already in use, change `SIMONE_PORT`, `SIMONE_BOARD_PORT` or `SIMONE_DATABASE_PORT` in
  `.env`.
- Videos work too: each costs about $1 to $4, and drawing one is slow in Docker (a
  90-second video took 6 minutes on a recent Mac). Videos are kept inside Docker: **Download** saves
  one to your computer. **Show in folder** only works on a Mac without Docker.

Simone has no login. Docker makes it reachable only from your own computer: keep it that way, and
don't put it on a public server.

**Langfuse (optional)** records every AI call and its cost. Fill in its two keys and its address in
`.env`. Simone still reads its prompts from the files in `prompts/`, so there is nothing else to do.

To read the prompts from your Langfuse instead, first upload them from the `main` branch with
`uv run python -m scripts.push_prompts` (needs [uv](https://docs.astral.sh/uv/)), then set
`SIMONE_USE_LOCAL_PROMPTS=false`. Simone stops, before spending anything, if the two differ.

## Run it without Docker

You need [uv](https://docs.astral.sh/uv/), Node 22 or newer, pnpm, and Docker for the database only.

1. `cp .env.example .env`, then fill in `OPENROUTER_API_KEY` and `EXA_API_KEY`.
2. `docker compose up -d postgres` (on `127.0.0.1:5433`; creates `simone` and `simone_test`)
3. `uv sync`, then `uv run alembic upgrade head`
4. `uv run simone`: the API on http://localhost:8000, with its docs at http://localhost:8000/docs
5. In `frontend/`: `pnpm install`, then `pnpm dev`: the board on http://localhost:5173

Run Simone one way or the other, never both at once: they share the database, and a server that
starts marks the other one's unfinished work as stopped.

## Making videos

Simone can turn a board brief's script into a 60-second vertical video in the editorial card
look: Opus plans a stack of cards (headline, words and a picture each) timed to the voice. Each
photo card tries, in order, a real video clip, a real Wikimedia Commons photo, an AI video clip
(Veo 3.1 Lite), then an AI image (Seedream). A card about something no camera could film gets an
animated diagram first. Real named people, places and borders never get
AI pictures, and Opus checks every picture before a card shows it.

**Tools it needs without Docker** (the Docker image has them; checked every time, with how to fix
anything missing):

| Tool | Install |
|---|---|
| Node 22 or newer, with `npx` | `brew install node` (or `nvm install 22`) |
| FFmpeg and FFprobe | `brew install ffmpeg` |
| HyperFrames' Chrome | `npx --yes hyperframes@0.9.58 browser ensure` |

HyperFrames itself is never installed: it runs through `npx` at the pinned version, with its
telemetry turned off. Renders need the network (npm on first use, and GSAP's CDN).

**Make a video** with the **Make video** button on a Script ready card. The card shows each
step, and moves to **Video ready** when it's done. Videos are made one at a time; the others
wait their turn. Or from the terminal, with the server running (the topic's id is in
http://localhost:8000/briefs):

```sh
uv run make_video <brief_id>
```

It asks the server for the video and prints each step until it's ready or failed. Videos go to
the video library, `~/Library/Application Support/Simone/videos/<YYYY-MM-DD> <topic>/`, as
`<topic>.mp4` and `credits.txt` (not Downloads: macOS can stop the server reading files there; in Docker they stay
inside Docker). If one
fails, the card names the step and why; **Retry (allows $4 more)** continues where it stopped,
without redoing saved work (voice, plan, pictures). **Stop** on a waiting or making card stops it ("Video stopped");
a video being made finishes its current paid call first. A finished video opens in the card's
panel with its cost, credits, the script, **Download** and **Show in folder**. A video never spends past
its limit, and gives up after an hour.

Optional settings in `.env` (the two folders only work without Docker): `SIMONE_VIDEOS_DIR` (where videos are saved),
`SIMONE_VIDEO_WORK_DIR` (each video's working folder, default
`~/Library/Application Support/Simone/video-work`), `SIMONE_VIDEO_COST_LIMIT_USD` (what each
try may spend, default 4) and `SIMONE_RENDER_TIME_LIMIT_SECONDS` (default 900, or 2700 in Docker).

## Quality gates

```sh
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

## Licence

Simone is free for anyone to use, under the [MIT licence](LICENSE). The fonts in
`src/agents/video/cards/fonts/` have their own open licence, kept beside them, and the sounds in
`src/agents/video/cards/sounds/` are public domain.
