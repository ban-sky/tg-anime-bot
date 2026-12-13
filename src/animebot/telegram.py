from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from telethon.errors import FloodWaitError

from animebot.guard import AccountGuard
from animebot.userbot import is_auth_error

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1024 * 1024


class TelegramDownloadError(RuntimeError):
    pass


class TelegramAuthError(TelegramDownloadError):
    """The session itself is unusable; retrying will not help."""


class DownloadCancelled(RuntimeError):
    pass


@dataclass(slots=True)
class TelegramFile:
    name: str
    size: int
    file_id: int | None = None
    unique_id: str | None = None
    media: Any = None


class TelegramDownloaderProtocol(Protocol):
    async def resolve(self, client: Any, channel: str, message_id: int) -> TelegramFile: ...

    async def download(
        self,
        client: Any,
        file: TelegramFile,
        destination: Path,
        *,
        task_id: str,
        on_progress: Callable[[int, int], Awaitable[None]] | None = None,
        is_cancelled: Callable[[], Awaitable[bool]] | None = None,
    ) -> Path: ...


class TelegramDownloader:
    def __init__(
        self,
        guard: AccountGuard,
        *,
        speed_limit_mbps: float = 5,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._guard = guard
        self._bytes_per_second = max(speed_limit_mbps, 0.1) * 1024 * 1024
        self._sleep = sleep or asyncio.sleep
        self._next_slot = 0.0

    async def resolve(self, client: Any, channel: str, message_id: int) -> TelegramFile:
        try:
            message = await client.get_messages(channel, ids=message_id)
        except FloodWaitError as exc:
            await self._flood(exc)
            raise TelegramDownloadError(f"Telegram 限流：等待 {exc.seconds}s") from exc
        except Exception as exc:  # noqa: BLE001
            error = await self._wrap(exc, "读取频道消息失败")
            raise error from exc

        if message is None:
            raise TelegramDownloadError(f"频道 {channel} 中找不到消息 {message_id}")
        media = getattr(message, "media", None)
        file = getattr(message, "file", None)
        if media is None or file is None:
            raise TelegramDownloadError("该消息不是可下载的文件/视频")
        name = getattr(file, "name", None) or f"{channel}-{message_id}.bin"
        size = int(getattr(file, "size", 0) or 0)
        return TelegramFile(
            name=name,
            size=size,
            file_id=getattr(file, "id", None),
            unique_id=str(getattr(file, "unique_id", "") or "") or None,
            media=media,
        )

    async def download(
        self,
        client: Any,
        file: TelegramFile,
        destination: Path,
        *,
        task_id: str,
        on_progress: Callable[[int, int], Awaitable[None]] | None = None,
        is_cancelled: Callable[[], Awaitable[bool]] | None = None,
    ) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        part = destination.with_name(destination.name + ".part")
        offset = part.stat().st_size if part.exists() else 0
        if file.size and offset > file.size:
            part.unlink()
            offset = 0
        if file.size and offset == file.size:
            part.replace(destination)
            return destination

        mode = "ab" if offset else "wb"
        try:
            with part.open(mode) as handle:
                async for chunk in client.iter_download(
                    file.media, offset=offset, request_size=CHUNK_SIZE
                ):
                    if is_cancelled is not None and await is_cancelled():
                        raise DownloadCancelled
                    handle.write(chunk)
                    offset += len(chunk)
                    if on_progress is not None:
                        await on_progress(offset, file.size)
                    await self._throttle(len(chunk))
        except FloodWaitError as exc:
            await self._flood(exc)
            raise TelegramDownloadError(f"下载被限流：等待 {exc.seconds}s") from exc
        except DownloadCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            error = await self._wrap(exc, "下载失败")
            raise error from exc

        part.replace(destination)
        return destination

    async def _throttle(self, size: int) -> None:
        now = time.monotonic()
        self._next_slot = max(self._next_slot, now) + size / self._bytes_per_second
        delay = self._next_slot - time.monotonic()
        if delay > 0:
            await self._sleep(delay)

    async def _flood(self, exc: FloodWaitError) -> None:
        await self._guard.record("floodwait", str(exc.seconds))
        if exc.seconds > 3600:
            await self._guard.enter_cooldown(24, f"FloodWait {exc.seconds}s 超过 1 小时")

    async def _wrap(self, exc: BaseException, action: str) -> TelegramDownloadError:
        if is_auth_error(exc):
            await self._guard.record("auth_error", str(exc)[:200])
            return TelegramAuthError(f"{action}：账号会话失效，请运行 animebot-login 重新登录")
        await self._guard.record("failure", str(exc)[:200])
        return TelegramDownloadError(f"{action}：{exc}")


def safe_download_name(name: str, fallback: str) -> str:
    cleaned = "".join(" " if ch in "/\\\0" else ch for ch in name).strip()
    cleaned = cleaned.replace("..", ".")
    if not cleaned:
        cleaned = fallback
    return cleaned[:180]


def human_size(size: int) -> str:
    if size <= 0:
        return "未知"
    if size < 1024**2:
        return f"{size / 1024:.0f} KB"
    if size < 1024**3:
        return f"{size / 1024**2:.1f} MB"
    return f"{size / 1024**3:.2f} GB"


def size_mb(size: int) -> int:
    return math.ceil(size / 1024**2) if size > 0 else 0
