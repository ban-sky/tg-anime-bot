from __future__ import annotations

import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

from animebot.bot.handlers import router
from animebot.bot.middlewares import AdminOnlyMiddleware
from animebot.config import Settings
from animebot.db import Database
from animebot.guard import AccountGuard

logger = logging.getLogger(__name__)

COMMANDS = [
    BotCommand(command="start", description="开始"),
    BotCommand(command="help", description="用法"),
    BotCommand(command="status", description="任务队列"),
    BotCommand(command="health", description="账号状态"),
    BotCommand(command="cancel", description="取消任务"),
]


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


async def run_bot(settings: Settings, db: Database, guard: AccountGuard) -> None:
    bot = build_bot(settings)
    dispatcher = Dispatcher()
    dispatcher.message.outer_middleware(AdminOnlyMiddleware(settings.admin_user_id, db, guard))
    dispatcher.include_router(router)

    await bot.set_my_commands(COMMANDS)
    me = await bot.get_me()
    logger.info("bot started as @%s", me.username)
    try:
        await dispatcher.start_polling(bot, allowed_updates=["message"])
    finally:
        await bot.session.close()
