from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import aiohttp

from animebot.telegram import DownloadCancelled

logger = logging.getLogger(__name__)

CHUNK = 1024 * 1024


class HttpDownloadError(RuntimeError):
    pass


class HttpDownloader:
    """Anonymous HTTP(S) downloads with Range resume and a shared speed cap."""

    def __init__(
        self,
        *,
        speed_limit_mbps: float = 5,
        timeout: float = 60,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._bytes_per_second = max(speed_limit_mbps, 0.1) * 1024 * 1024
        self._timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=timeout)
        self._sleep = sleep or asyncio.sleep
        self._next_slot = 0.0

    async def download(
        self,
        url: str,
        destination: Path,
        *,
        on_progress: Callable[[int, int], Awaitable[None]] | None = None,
        is_cancelled: Callable[[], Awaitable[bool]] | None = None,
    ) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            return await self._download(url, destination, on_progress, is_cancelled, True)
        except DownloadCancelled:
            raise
        except HttpDownloadError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HttpDownloadError(f"直链下载失败：{exc}") from exc

    async def _download(
        self,
        url: str,
        destination: Path,
        on_progress: Callable[[int, int], Awaitable[None]] | None,
        is_cancelled: Callable[[], Awaitable[bool]] | None,
        allow_restart: bool,
    ) -> Path:
        part = destination.with_name(destination.name + ".part")
        offset = part.stat().st_size if part.exists() else 0
        headers = {"Range": f"bytes={offset}-"} if offset else {}

        async with aiohttp.ClientSession(timeout=self._timeout) as session:
            async with session.get(url, headers=headers) as resp:
                if resp.status == 416 and allow_restart:
                    part.unlink(missing_ok=True)
                    return await self._download(url, destination, on_progress, is_cancelled, False)
                if resp.status not in (200, 206):
                    raise HttpDownloadError(f"直链返回 HTTP {resp.status}")

                if resp.status == 200 and offset:
                    logger.info("server ignored Range, restarting %s", destination.name)
                    offset = 0
                length = int(resp.headers.get("Content-Length") or 0)
                total = offset + length if resp.status == 206 else length
                mode = "ab" if offset else "wb"

                with part.open(mode) as handle:
                    async for chunk in resp.content.iter_chunked(CHUNK):
                        if is_cancelled is not None and await is_cancelled():
                            raise DownloadCancelled
                        handle.write(chunk)
                        offset += len(chunk)
                        if on_progress is not None:
                            await on_progress(offset, total)
                        await self._throttle(len(chunk))

        part.replace(destination)
        return destination

    async def _throttle(self, size: int) -> None:
        now = time.monotonic()
        self._next_slot = max(self._next_slot, now) + size / self._bytes_per_second
        delay = self._next_slot - time.monotonic()
        if delay > 0:
            await self._sleep(delay)
