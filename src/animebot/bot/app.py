from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import BotCommand

from animebot.bot.handlers import router
from animebot.bot.middlewares import AdminOnlyMiddleware
from animebot.config import Settings
from animebot.db import Database
from animebot.guard import AccountGuard
from animebot.models import Task
from animebot.worker import TaskWorker

logger = logging.getLogger(__name__)

COMMANDS = [
    BotCommand(command="start", description="开始"),
    BotCommand(command="help", description="用法"),
    BotCommand(command="status", description="任务队列"),
    BotCommand(command="health", description="账号状态"),
    BotCommand(command="cancel", description="取消任务"),
    BotCommand(command="retry", description="重试失败/取消的任务"),
]


class BotNotifier:
    """Edits the task status message in place, falling back to a fresh message."""

    def __init__(self, bot: Bot, admin_user_id: int = 0) -> None:
        self._bot = bot
        self._admin_user_id = admin_user_id

    async def send_admin(self, text: str) -> None:
        if not self._admin_user_id:
            return
        try:
            await self._bot.send_message(self._admin_user_id, text)
        except TelegramAPIError:
            logger.exception("failed to send admin notification")

    async def update(self, task: Task, text: str) -> int | None:
        if not task.chat_id:
            return None
        if task.status_message_id:
            try:
                await self._bot.edit_message_text(
                    chat_id=task.chat_id,
                    message_id=task.status_message_id,
                    text=text,
                )
                return task.status_message_id
            except TelegramBadRequest as exc:
                if "message is not modified" in str(exc):
                    return task.status_message_id
                logger.warning("cannot edit task %s message: %s", task.id, exc)
            except TelegramAPIError as exc:
                logger.warning("cannot edit task %s message: %s", task.id, exc)
        message = await self._bot.send_message(task.chat_id, text)
        return message.message_id


def build_bot(settings: Settings) -> Bot:
    if settings.bot_proxy_url:
        session = AiohttpSession(proxy=settings.bot_proxy_url)
    else:
        session = AiohttpSession()
    return Bot(
        token=settings.bot_token.get_secret_value(),
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True),
    )


async def run_bot(
    settings: Settings,
    db: Database,
    guard: AccountGuard,
    worker: TaskWorker | None = None,
) -> None:
    bot = build_bot(settings)
    dispatcher = Dispatcher()
    dispatcher.message.outer_middleware(AdminOnlyMiddleware(settings.admin_user_id, db, guard))
    dispatcher.include_router(router)

    notifier = BotNotifier(bot, settings.admin_user_id)
    guard.set_notifier(notifier.send_admin)
    worker_task: asyncio.Task[None] | None = None
    if worker is not None:
        worker.set_notifier(notifier)
        worker_task = asyncio.create_task(worker.run_forever(), name="animebot-worker")

    await bot.set_my_commands(COMMANDS)
    me = await bot.get_me()
    logger.info("bot started as @%s", me.username)
    try:
        await dispatcher.start_polling(bot, allowed_updates=["message"])
    finally:
        if worker is not None:
            worker.stop()
        if worker_task is not None:
            worker_task.cancel()
            with suppress(asyncio.CancelledError):
                await worker_task
        await bot.session.close()
