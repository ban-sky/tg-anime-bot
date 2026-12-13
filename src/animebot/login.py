from __future__ import annotations

import argparse
import asyncio
import getpass
import sys

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError

from animebot.config import Settings
from animebot.userbot import build_proxy


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="animebot-login",
        description="登录 Telethon 小号并保存会话（养号期只登录一次，之后保持静置）",
    )
    parser.add_argument("--phone", help="手机号，含国际区号，例如 +8613800000000")
    return parser


async def login(settings: Settings, phone: str | None) -> int:
    settings.ensure_dirs()
    proxy, connection = build_proxy(settings)
    client = TelegramClient(
        str(settings.telegram_session_path),
        settings.telegram_api_id,
        settings.telegram_api_hash.get_secret_value() if settings.telegram_api_hash else "",
        proxy=proxy,
        connection=connection,
        device_model="tg-anime-bot",
        system_version="1.0",
        app_version="0.1",
    )

    number = phone or (await asyncio.to_thread(input, "手机号（含 +86）: ")).strip()
    await client.connect()
    if not await client.is_user_authorized():
        await client.send_code_request(number)
        code = (await asyncio.to_thread(input, "Telegram 验证码: ")).strip()
        try:
            await client.sign_in(phone=number, code=code)
        except SessionPasswordNeededError:
            password = await asyncio.to_thread(getpass.getpass, "两步验证密码（没有直接回车）: ")
            await client.sign_in(password=password)
    me = await client.get_me()
    print(f"登录成功：{me.id} @{me.username or '-'}")
    print(f"会话已保存：{settings.telegram_session_path}")
    print("提示：登录后请保持静置，不要在养号期内读取频道或下载文件。")
    await client.disconnect()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = Settings()
    if not settings.telegram_api_id or settings.telegram_api_hash is None:
        print("错误：先在 .env 配置 TELEGRAM_API_ID 与 TELEGRAM_API_HASH", file=sys.stderr)
        return 2
    try:
        return asyncio.run(login(settings, args.phone))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
