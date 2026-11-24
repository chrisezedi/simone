# Simone

Simone takes a topic and returns a research brief built only from quote-verified, sourced facts.
Every fact carries an exact quote that code has checked against its source page.
Design lives in [docs/specs](docs/specs); feature plans and briefs live in [docs/plans](docs/plans).

## Setup

1. Start Docker Desktop.
2. `docker compose up -d` (Postgres with pgvector on `127.0.0.1:5433`; creates `simone` and `simone_test`).
3. `uv sync`
4. `cp .env.example .env` and fill in your keys. Never commit `.env`.
5. `uv run --env-file .env alembic upgrade head` (creates the schema in `DATABASE_URL`).

## Quality gates

```sh
uv run --env-file .env pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src scripts
```
