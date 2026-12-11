#!/bin/bash
# Stop hook: before Claude may finish, run the fast checks (ruff lint, ruff format, mypy)
# if any Python file has uncommitted changes. Exit 2 sends the errors back to Claude,
# which must fix them before it can stop. Takes about 2 seconds.
cd "$CLAUDE_PROJECT_DIR" || exit 0
if ! git status --porcelain -- '*.py' | grep -q .; then
  exit 0
fi
check_output=$(
  { uv run ruff check . && uv run ruff format --check . && uv run mypy; } 2>&1
) || {
  echo "Fast checks failed. Fix these before finishing:" >&2
  echo "$check_output" >&2
  exit 2
}
exit 0
