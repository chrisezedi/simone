# Simone

Simone takes a topic, researches it, writes a script and can turn it into a short video. Every fact
carries an exact quote that code has checked against its source page.

## Start it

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
- Videos work too: each costs about $1 to $4, and drawing one takes a while (a 90-second video
  took 6 minutes on a recent Mac). Videos are kept inside Docker: **Download** saves one to your
  computer.

Simone has no login. Docker makes it reachable only from your own computer: keep it that way, and
don't put it on a public server.

**Langfuse (optional)** records every AI call and its cost. Fill in its two keys and its address in
`.env`. Simone still reads its prompts from the files in `prompts/`, so there is nothing else to do.

To read the prompts from your Langfuse instead, first upload them from the `main` branch with
`uv run python -m scripts.push_prompts` (needs [uv](https://docs.astral.sh/uv/)), then set
`SIMONE_USE_LOCAL_PROMPTS=false`. Simone stops, before spending anything, if the two differ.

## Making videos

Simone can turn a board brief's script into a 60-second vertical video in the editorial card
look: Opus plans a stack of cards (headline, words and a picture each) timed to the voice. Each
photo card tries, in order, a real video clip, a real Wikimedia Commons photo, an AI video clip
(Veo 3.1 Lite), then an AI image (Seedream). A card about something no camera could film gets an
animated diagram first. Real named people, places and borders never get
AI pictures, and Opus checks every picture before a card shows it.

**Make a video** with the **Make video** button on a Script ready card. The card shows each
step, and moves to **Video ready** when it's done. Videos are made one at a time; the others
wait their turn.

If one fails, the card names the step and why; **Retry (allows $4 more)** continues where it
stopped, without redoing saved work (voice, plan, pictures). **Stop** on a waiting or making card
stops it ("Video stopped"); a video being made finishes its current paid call first. A finished
video opens in the card's panel with its cost, credits, the script and **Download**. A video never
spends past its limit, and gives up after an hour.

Optional settings in `.env`: `SIMONE_VIDEO_COST_LIMIT_USD` (what each try may spend, default 4) and
`SIMONE_RENDER_TIME_LIMIT_SECONDS` (how long drawing may take, default 2700).

## Checks before changing the code

These run on your computer, so they need [uv](https://docs.astral.sh/uv/). The tests use their own
database, `simone_test`.

```sh
docker compose up -d postgres
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

## Licence

Simone is free for anyone to use, under the [MIT licence](LICENSE). The fonts in
`src/agents/video/cards/fonts/` have their own open licence, kept beside them, and the sounds in
`src/agents/video/cards/sounds/` are public domain.
