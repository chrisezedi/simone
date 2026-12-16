"""The guard that keeps other websites from pressing the board's buttons.

A browser tells the server which website a button was pressed from (the ``Origin`` header). A
request from a website that is not the board, nor the server's own page, is refused with 403.
A request with no ``Origin`` (curl, a script) is allowed. Routes that change something put
``board_only_guard(settings)`` in their ``dependencies``.
"""

from fastapi import Depends, HTTPException, Request, params

from core.config import Settings

FOREIGN_ORIGIN_REFUSED = "Only the board can do that."


def _origins_allowed_to_press_buttons(settings: Settings) -> frozenset[str]:
    """The board addresses plus the server's own address, so its /docs page keeps working."""
    own_addresses = (f"http://localhost:{settings.port}", f"http://127.0.0.1:{settings.port}")
    return frozenset((*settings.cors_origins, *own_addresses))


def board_only_guard(settings: Settings) -> list[params.Depends]:
    """The ``dependencies`` list that refuses requests from other websites with 403."""
    allowed_origins = _origins_allowed_to_press_buttons(settings)

    def refuse_foreign_websites(request: Request) -> None:
        origin = request.headers.get("origin")
        if origin is not None and origin not in allowed_origins:
            raise HTTPException(status_code=403, detail=FOREIGN_ORIGIN_REFUSED)

    return [Depends(refuse_foreign_websites)]
