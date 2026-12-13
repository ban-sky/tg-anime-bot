from __future__ import annotations

import logging
from typing import Any

from telethon import TelegramClient
from telethon.errors import (
    AuthKeyUnregisteredError,
    FloodWaitError,
    SessionRevokedError,
    UnauthorizedError,
    UserDeactivatedBanError,
    UserDeactivatedError,
)
from telethon.network import ConnectionTcpFull, ConnectionTcpMTProxyRandomizedIntermediate

from animebot.config import Settings
from animebot.guard import AccountGuard
from animebot.models import Phase

logger = logging.getLogger(__name__)

AUTH_ERRORS = (
    AuthKeyUnregisteredError,
    SessionRevokedError,
    UnauthorizedError,
    UserDeactivatedError,
    UserDeactivatedBanError,
)


class UserbotUnavailable(RuntimeError):
    pass


def build_proxy(settings: Settings) -> tuple[Any, Any]:
    """Return the Telethon ``proxy`` argument and connection class."""
    kind = settings.mt_proxy_type
    if kind == "none":
        return None, ConnectionTcpFull
    if not settings.mt_proxy_host or not settings.mt_proxy_port:
        raise ValueError("MT_PROXY_HOST / MT_PROXY_PORT 未配置")
    if kind == "mtproxy":
        if not settings.mt_proxy_secret:
            raise ValueError("MT_PROXY_SECRET 未配置")
        return (
            (
                settings.mt_proxy_host,
                settings.mt_proxy_port,
                settings.mt_proxy_secret.get_secret_value(),
            ),
            ConnectionTcpMTProxyRandomizedIntermediate,
        )
    proxy: dict[str, Any] = {
        "proxy_type": "socks5",
        "addr": settings.mt_proxy_host,
        "port": settings.mt_proxy_port,
        "rdns": True,
    }
    if settings.mt_proxy_user:
        proxy["username"] = settings.mt_proxy_user
    if settings.mt_proxy_pass:
        proxy["password"] = settings.mt_proxy_pass.get_secret_value()
    return proxy, ConnectionTcpFull


def is_auth_error(exc: BaseException) -> bool:
    if isinstance(exc, AUTH_ERRORS):
        return True
    text = str(exc).lower()
    return any(
        marker in text
        for marker in ("authkeyunregistered", "sessionrevoked", "userdeactivated", "unauthorized")
    )


def flood_wait_seconds(exc: BaseException) -> int:
    if isinstance(exc, FloodWaitError):
        return int(exc.seconds)
    return 0


class UserbotClient:
    """Telethon session guarded by the account's warm-up phase."""

    def __init__(self, settings: Settings, guard: AccountGuard) -> None:
        self._settings = settings
        self._guard = guard
        self._client: TelegramClient | None = None
        self._reason: str | None = None

    @property
    def available(self) -> bool:
        return self._client is not None and self._client.is_connected()

    @property
    def reason(self) -> str | None:
        return self._reason

    @property
    def client(self) -> TelegramClient:
        if self._client is None:
            raise UserbotUnavailable(self._reason or "userbot 未启动")
        return self._client

    def readiness(self) -> tuple[bool, str]:
        settings = self._settings
        if not settings.account_enabled:
            return False, "ACCOUNT_ENABLED=false，userbot 已停用"
        if settings.account_created_at is None:
            return False, "未设置 ACCOUNT_CREATED_AT，先登记小号注册日期"
        if not settings.telegram_api_id or settings.telegram_api_hash is None:
            return False, "未配置 TELEGRAM_API_ID / TELEGRAM_API_HASH"
        phase = self._guard.phase()
        if phase is Phase.QUIET:
            return (
                False,
                f"养号期第 {self._guard.day_index()}/14 天，userbot 不启动（0 读 0 下）",
            )
        return True, ""

    async def start(self) -> bool:
        ok, reason = self.readiness()
        if not ok:
            self._reason = reason
            logger.info("userbot 不启动：%s", reason)
            return False

        try:
            proxy, connection = build_proxy(self._settings)
        except ValueError as exc:
            self._reason = str(exc)
            logger.error("userbot 代理配置错误：%s", exc)
            return False

        client = TelegramClient(
            str(self._settings.telegram_session_path),
            self._settings.telegram_api_id,
            self._settings.telegram_api_hash.get_secret_value(),  # type: ignore[union-attr]
            proxy=proxy,
            connection=connection,
            device_model="tg-anime-bot",
            system_version="1.0",
            app_version="0.1",
        )
        try:
            await client.connect()
            if not await client.is_user_authorized():
                await client.disconnect()
                self._reason = "Telethon 会话未登录，请运行 animebot-login"
                logger.warning(self._reason)
                return False
            me = await client.get_me()
        except Exception as exc:  # noqa: BLE001 - report and keep the bot alive
            self._reason = f"userbot 连接失败：{exc}"
            logger.error(self._reason)
            await client.disconnect()
            return False

        self._client = client
        self._reason = None
        username = f"@{me.username}" if me and me.username else str(me.id if me else "?")
        logger.info("userbot started as %s (%s)", username, self._guard.status_line())
        return True

    async def invalidate(self, reason: str) -> None:
        """Stop using this session until the operator logs in again."""
        self._reason = reason
        client = self._client
        self._client = None
        if client is not None:
            try:
                await client.disconnect()
            except Exception as exc:  # noqa: BLE001 - we are already disabling it
                logger.debug("disconnect after invalidate failed: %s", exc)
        logger.warning("userbot 已停用：%s", reason)

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.disconnect()
            self._client = None

    async def __aenter__(self) -> UserbotClient:
        await self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.stop()
