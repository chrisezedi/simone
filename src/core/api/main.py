"""Uvicorn entry point: ``uv run uvicorn core.api.main:app``.

Uvicorn binds to 127.0.0.1:8000 by default; keep it that way (localhost only, spec Q26).
The app is built at import time from the environment and ``.env``, so a missing key fails fast.
"""

from core.api.app import build_app

app = build_app()
