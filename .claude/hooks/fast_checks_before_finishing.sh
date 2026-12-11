#!/bin/bash
# Stop hook: before Claude may finish, run the fast checks (ruff lint, ruff format, mypy).
# Always runs (about 2 seconds), even on a clean tree, because /execute commits after every
# task. Exit 2 sends the errors back to Claude, which must fix them before it can stop.
cd "$CLAUDE_PROJECT_DIR" || exit 0
check_output=$(
  { uv run ruff check . && uv run ruff format --check . && uv run mypy; } 2>&1
) || {
  echo "Fast checks failed. Fix these before finishing:" >&2
  echo "$check_output" >&2
  exit 2
}
exit 0
