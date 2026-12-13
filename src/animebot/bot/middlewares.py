from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject

from animebot.db import Database
from animebot.guard import AccountGuard

logger = logging.getLogger(__name__)


class AdminOnlyMiddleware(BaseMiddleware):
    """Private bot: only the configured admin may talk to it, everyone else is ignored."""

    def __init__(self, admin_user_id: int, db: Database, guard: AccountGuard) -> None:
        self._admin_user_id = admin_user_id
        self._db = db
        self._guard = guard

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        user_id = getattr(user, "id", None)
        if user_id != self._admin_user_id:
            if isinstance(event, Message):
                logger.info("ignored message from non-admin user_id=%s", user_id)
            return None
        data["db"] = self._db
        data["guard"] = self._guard
        return await handler(event, data)
