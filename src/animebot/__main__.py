from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from animebot import __version__
from animebot.bot.app import run_bot
from animebot.clock import SystemClock
from animebot.config import Settings
from animebot.db import Database
from animebot.guard import AccountGuard
from animebot.http_source import HttpDownloader
from animebot.metadata import BangumiClient, MetadataResolver, TmdbClient
from animebot.organizer import Organizer
from animebot.qbittorrent import QbitClient
from animebot.telegram import TelegramDownloader
from animebot.userbot import UserbotClient
from animebot.worker import TaskWorker

logger = logging.getLogger("animebot")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="animebot", description="Telegram 动漫下载机器人")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--check",
        action="store_true",
        help="只检查配置与数据库，不连接 Telegram，适合部署前自检",
    )
    return parser


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


async def amain(args: argparse.Namespace) -> int:
    setup_logging()
    settings = Settings()
    settings.ensure_dirs()

    db = Database(settings.database_path)
    await db.connect()
    try:
        recovered = await db.recover_running()
        if recovered:
            logger.info("recovered %d interrupted task(s) back to QUEUED", recovered)
        guard = AccountGuard(db, settings, SystemClock())

        if args.check:
            token = settings.bot_token.get_secret_value()
            masked = token[:6] + "…" + token[-2:] if len(token) > 10 else "***"
            logger.info("config OK · bot token %s", masked)
            logger.info("admin user id: %s", settings.admin_user_id)
            logger.info("database: %s", settings.database_path)
            logger.info("media dir: %s", settings.media_dir)
            logger.info("qBittorrent: %s", settings.qbit_url)
            logger.info("account: %s", guard.status_line())
            logger.info("guard health: %s", await guard.health())
            ready, reason = UserbotClient(settings, guard).readiness()
            logger.info("userbot: %s", "ready" if ready else reason)
            return 0

        if not settings.account_enabled:
            logger.warning("ACCOUNT_ENABLED=false，userbot 不会启动，仅 Bot 可用")

        qbit = QbitClient(
            settings.qbit_url,
            settings.qbit_username,
            settings.qbit_password.get_secret_value(),
            save_path=settings.qbit_save_path,
            speed_limit_mbps=settings.speed_limit_mbps,
        )
        await qbit.start()
        userbot = UserbotClient(settings, guard)
        await userbot.start()
        resolver = MetadataResolver(
            BangumiClient(user_agent=settings.bangumi_user_agent)
            if settings.bangumi_enabled
            else None,
            TmdbClient(settings.tmdb_api_key.get_secret_value())
            if settings.tmdb_api_key is not None
            else None,
        )
        worker = TaskWorker(
            db,
            qbit,
            Organizer(settings.media_dir, settings.unidentified_dir),
            clock=SystemClock(),
            userbot=userbot,
            downloader=TelegramDownloader(guard, speed_limit_mbps=settings.speed_limit_mbps),
            guard=guard,
            download_dir=settings.download_dir / "telegram",
            resolver=resolver,
            http_downloader=HttpDownloader(speed_limit_mbps=settings.speed_limit_mbps),
        )
        logger.info("qBittorrent: %s (save path %s)", settings.qbit_url, settings.qbit_save_path)
        try:
            await run_bot(settings, db, guard, worker)
        finally:
            worker.stop()
            await userbot.stop()
            await qbit.close()
        return 0
    finally:
        await db.close()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(amain(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
