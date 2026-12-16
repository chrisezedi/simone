"""Persistence for connected accounts: the one saved login per social platform (publisher
agent). Saving replaces the whole login for that platform; forgetting removes it."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlmodel import Session, col, delete, select, update

from core.db.models import ConnectedAccountRow

__all__ = [
    "ConnectedAccount",
    "SocialPlatform",
    "empty_refresh_token_if_still",
    "forget_connected_account",
    "get_connected_account",
    "save_connected_account",
]

SocialPlatform = Literal["youtube"]


@dataclass(frozen=True)
class ConnectedAccount:
    """One platform's saved login, as stored. The refresh token never shows when printed."""

    platform: SocialPlatform
    channel_id: str
    channel_title: str
    channel_handle: str | None
    refresh_token: str | None = field(repr=False)
    login_expires_at: datetime | None
    connected_at: datetime
    updated_at: datetime


def get_connected_account(session: Session, platform: SocialPlatform) -> ConnectedAccount | None:
    """The saved login for ``platform``; ``None`` when nothing is connected."""
    row = session.exec(
        select(ConnectedAccountRow).where(col(ConnectedAccountRow.platform) == platform)
    ).first()
    if row is None:
        return None
    return ConnectedAccount(
        platform=platform,
        channel_id=row.channel_id,
        channel_title=row.channel_title,
        channel_handle=row.channel_handle,
        refresh_token=row.refresh_token,
        login_expires_at=row.login_expires_at,
        connected_at=row.connected_at,
        updated_at=row.updated_at,
    )


def save_connected_account(
    session: Session,
    *,
    platform: SocialPlatform,
    channel_id: str,
    channel_title: str,
    channel_handle: str | None,
    refresh_token: str | None,
    login_expires_at: datetime | None,
) -> None:
    """Save the login for ``platform``, replacing any earlier one entirely and setting both
    ``connected_at`` and ``updated_at`` to now."""
    values = {
        "channel_id": channel_id,
        "channel_title": channel_title,
        "channel_handle": channel_handle,
        "refresh_token": refresh_token,
        "login_expires_at": login_expires_at,
        "connected_at": sa.func.now(),
        "updated_at": sa.func.now(),
    }
    statement = postgres_insert(ConnectedAccountRow).values(platform=platform, **values)
    session.execute(statement.on_conflict_do_update(index_elements=["platform"], set_=values))
    session.commit()


def forget_connected_account(session: Session, platform: SocialPlatform) -> None:
    """Remove the saved login for ``platform``; nothing happens when there is none."""
    session.execute(
        delete(ConnectedAccountRow).where(col(ConnectedAccountRow.platform) == platform)
    )
    session.commit()


def empty_refresh_token_if_still(
    session: Session, platform: SocialPlatform, refresh_token: str
) -> bool:
    """Empty the saved refresh token, but only when it is still ``refresh_token`` (the one that
    was tried). A newer login saved meanwhile, or a disconnect, is left alone. Returns ``True``
    when the token was emptied."""
    statement = (
        update(ConnectedAccountRow)
        .where(
            col(ConnectedAccountRow.platform) == platform,
            col(ConnectedAccountRow.refresh_token) == refresh_token,
        )
        .values(refresh_token=None, updated_at=sa.func.now())
        .returning(col(ConnectedAccountRow.platform))
    )
    emptied = session.execute(statement).first() is not None
    session.commit()
    return emptied
