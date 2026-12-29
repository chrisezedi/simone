# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

- Start Postgres: `docker compose up -d postgres` (pgvector on 127.0.0.1:5433, databases `simone` and `simone_test`)
- Everything in Docker instead: `docker compose up` (database, server and board). One way or the other, never both: they share the database, and a server that starts marks the other one's unfinished work as stopped. An agent testing this uses its own `COMPOSE_PROJECT_NAME` and ports, never the owner's
- Migrate: `uv run alembic upgrade head`
- Run the server: `uv run simone` (localhost:8000; never bind 0.0.0.0. The one exception is inside the container, set in `docker-compose.yml`, where every published port must start with `127.0.0.1:`)
- All tests: `uv run pytest` · one file: `uv run pytest tests/path/test_file.py` · one test: add `::test_name`
- Live tests (real services, cost money): `SIMONE_LIVE=1 uv run pytest -m live`
- Lint / format / types: `uv run ruff check .` · `uv run ruff format --check .` · `uv run mypy`
- Frontend (in `frontend/`, pnpm): `pnpm dev` · `pnpm test` · `pnpm typecheck` · `pnpm lint` · `pnpm gen:api` (regenerates the API client from the server's OpenAPI)
- Push prompt files to Langfuse (only from `main`, nothing uncommitted): `uv run python -m scripts.push_prompts`
- Full HD posts to Instagram need `cloudflared` (in the Docker image; without Docker, `brew install cloudflared`): it opens a temporary public link to the one video while Instagram downloads it. Without it nothing is posted there: never send a smaller or softer video to any platform (owner's rule). Tests and the pretend Instagram never open a public link.
- Make a video from a board brief (server running): `uv run make_video <brief_id>`

## How the pieces fit

- `src/agents/` holds one folder per agent: `research` (topic → quote-verified brief), `scriptwriter` (brief → script), `video` (script → card video), `publisher` (finished video → post draft; Google login and, later, uploads). `src/core/` is what they share: board API, database, LLM client, settings, costs, tracing, prompt sync. New code shared by two agents goes in `core`.
- Prompts live as files in `prompts/` (one subfolder per agent besides research) and are the source of truth; Langfuse `production` holds a copy. With `SIMONE_USE_LOCAL_PROMPTS=true` the app and the experiment and judge test commands run on the files (the app then needs no Langfuse), so test a prompt edit on a branch that way; `production` means merged, so push from `main` after merging. With Langfuse on, a board job or run command stops before spending money when a prompt it needs differs from its file, and the server warns at startup about script and post prompts.
- The server reads video kit files from disk live, but Python code and prompts only at startup: restart `uv run simone` after changes.
- Tests only ever touch `simone_test`; `TEST_DATABASE_URL` must point there because the schema is dropped every run.
- mypy is strict with `disallow_any_explicit`; no `Any`, no casts as escape hatches.

## Rules from the owner

- Readable code first: long, descriptive names; file and module names that can't be confused; one job per function; plain-English docstrings.
- Fix problems with general rules that work for every topic, not fixes for one video or topic. Find the root cause for free before spending money.
- Paid runs use the developer's own keys and money: ask before any of them, unless `CLAUDE.local.md` (each developer's own, never committed) allows it. Before a paid run, send any new or changed strict JSON answer format to Anthropic once via OpenRouter with `max_completion_tokens` ~16; read `error.metadata.raw` on refusal.
- Commit only what the code needs to run, plus `docs/glossary.md`, `docs/backlog.md`, `docs/dataset/*.json` and `prompts/`. Never commit specs, plans, briefs, ADRs, council or research notes, or diagrams (`docs/` is gitignored for this reason).
- Langfuse allows only 50 score deletions per day: get score ids, names and dates right before uploading. Resending with the same id, name and date replaces a score without deleting.

## Factory settings (see ~/.claude/WORKFLOW.md)

- Top layer the owner tests: the board UI (`frontend/`, `pnpm dev` on http://localhost:5173, talking to the API on :8000). For a backend-only slice, the API endpoints (http://localhost:8000/docs).
- Paid services: OpenRouter (Opus, Veo, Seedream), Exa, voice. Ask first, with an estimate, unless `CLAUDE.local.md` sets a limit. Set `SIMONE_VIDEO_COST_LIMIT_USD=1` for test runs. Reports show "Cost so far".
- Feature tester's own instance (never the owner's server on :8000 or the real database). Run the full `uv run pytest` first: it drops and rebuilds the `simone_test` schema, so it must never run while the tester is using it. Then, with `TEST` = the `TEST_DATABASE_URL` value from `.env`:
  - `DATABASE_URL=$TEST uv run alembic upgrade head`
  - Finished videos to publish: `uv run python -m tests.seed_finished_videos` (puts four topics with finished videos in `simone_test` and prints each video's file path; run it after the migration, as many times as needed, and only ever on the test database)
  - Pretend Google and YouTube (for the Connected accounts login): `uv run python -m tests.pretend_youtube --port 8002`
  - Pretend Instagram: `uv run python -m tests.pretend_instagram --port 8003` (`GET /pretend/posts` lists what was published; `POST /pretend/next-two-downloads-fail` makes the next Post fail; `POST /pretend/next-download-fails` makes Simone try a second link; `POST /pretend/next-publish-answer-is-lost` publishes but loses the answer)
  - API: `DATABASE_URL=$TEST SIMONE_PORT=8001 SIMONE_CORS_ORIGINS=http://localhost:5174 SIMONE_PRETEND_YOUTUBE_URL=http://127.0.0.1:8002 SIMONE_PRETEND_INSTAGRAM_URL=http://127.0.0.1:8003 INSTAGRAM_ACCESS_TOKEN=any-made-up-token YOUTUBE_CLIENT_ID=any-made-up-id YOUTUBE_CLIENT_SECRET=any-made-up-secret uv run simone` (with the test database, the login refuses to start without `SIMONE_PRETEND_YOUTUBE_URL`, so the real Google is never reached; without `SIMONE_PRETEND_INSTAGRAM_URL` Instagram shows as not connected)
  - Never publish to the real Instagram in a test: every reel there is public at once
  - Board: in `frontend/`, `VITE_SIMONE_API_URL=http://127.0.0.1:8001 pnpm dev --port 5174 --bypass-lock` (the lock otherwise refuses a second Vite while the owner's runs on :5173)
  - Stop only the processes you started.
- Parallel slices: not supported yet. There is one test database, so build Simone's slices one at a time.
- Ship: squash-merge the feature branch into `main` with one clear commit, delete the branch, restart `uv run simone` if an agent started it (otherwise tell the owner to restart). There is no remote.
- Work list: `docs/backlog.md` (To do / Done), always committed. "Do the next backlog task" means the top one that isn't waiting for anything, and only that one.
- Signals (for the watcher, not built yet): failed board runs, Langfuse traces and costs, judge scores.

## Docs

- What Simone's words mean: `docs/glossary.md` (committed).
- What is left to do: `docs/backlog.md` (committed).
- Everything else in `docs/` (specs, plans, briefs, council, research, diagrams) is working notes for features, kept locally and gitignored. They describe ideas that were tried, so they can be out of date: trust the code over them.

## Tried and dropped (don't propose again)

- 3D video looks (stage, director): read as toy-like and generic; replaced by the editorial card look, 3D code deleted (Dec 2026).
- Illustrated style (flat SVG drawings drawn by the model): owner said it looks bad.
- Continuous background music under card videos: the owner said no; card videos mix the voice alone.
- Hand-drawn circles as photo marks: arrows only.
- Copying a reference creator's palette, fonts or layout: Simone keeps its own look.
