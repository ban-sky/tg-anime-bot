from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse

from animebot.clock import Clock, SystemClock
from animebot.db import Database
from animebot.guard import AccountGuard, GuardError
from animebot.http_source import HttpDownloader, HttpDownloadError
from animebot.metadata import MetadataResolver
from animebot.models import Task, TaskKind, TaskState
from animebot.organizer import Organizer, OrganizeResult, collect_videos, parse_media_name
from animebot.qbittorrent import QbitClient, QbitError, TorrentStatus
from animebot.redact import redact
from animebot.telegram import (
    DownloadCancelled,
    TelegramAuthError,
    TelegramDownloaderProtocol,
    TelegramDownloadError,
    safe_download_name,
    size_mb,
)
from animebot.userbot import UserbotClient

logger = logging.getLogger(__name__)


class WorkerError(RuntimeError):
    pass


class Notifier(Protocol):
    async def update(self, task: Task, text: str) -> int | None: ...


@dataclass(slots=True)
class WorkerConfig:
    poll_interval: float = 5.0
    idle_interval: float = 5.0
    metadata_checks: int = 24
    stalled_timeout: float = 1800.0
    max_attempts: int = 3


class TaskWorker:
    def __init__(
        self,
        db: Database,
        qbit: QbitClient,
        organizer: Organizer,
        notifier: Notifier | None = None,
        *,
        config: WorkerConfig | None = None,
        clock: Clock | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        userbot: UserbotClient | None = None,
        downloader: TelegramDownloaderProtocol | None = None,
        guard: AccountGuard | None = None,
        download_dir: Path = Path("/downloads/telegram"),
        resolver: MetadataResolver | None = None,
        http_downloader: HttpDownloader | None = None,
    ) -> None:
        self._db = db
        self._qbit = qbit
        self._organizer = organizer
        self._notifier = notifier
        self._userbot = userbot
        self._downloader = downloader
        self._guard = guard
        self._download_dir = download_dir
        self._resolver = resolver
        self._http = http_downloader
        self._config = config or WorkerConfig()
        self._clock = clock or SystemClock()
        self._sleep = sleep or asyncio.sleep
        self._stop = asyncio.Event()
        self._last_notified: dict[str, int] = {}

    async def run_forever(self) -> None:
        logger.info("worker started")
        while not self._stop.is_set():
            task = await self._db.next_queued()
            if task is None:
                await self._sleep(self._config.idle_interval)
                continue
            await self.process(task)
        logger.info("worker stopped")

    def set_notifier(self, notifier: Notifier | None) -> None:
        self._notifier = notifier

    def stop(self) -> None:
        self._stop.set()

    async def process(self, task: Task) -> None:
        if task.state is not TaskState.QUEUED:
            return
        if task.plan is None:
            await self._fail(task, WorkerError("任务缺少下载计划"), immediate=True)
            return

        task.state = TaskState.FETCHING
        task.error = None
        await self._save(task)
        await self._notify(task, "⏳ 正在添加任务…")

        try:
            if task.kind is TaskKind.MAGNET:
                await self._process_magnet(task)
            elif task.kind is TaskKind.TELEGRAM_FILE:
                await self._process_telegram(task)
            elif task.kind is TaskKind.HTTP:
                await self._process_http(task)
            else:
                raise WorkerError(f"{task.kind.value} 下载将在后续版本接入")
        except asyncio.CancelledError:
            raise
        except DownloadCancelled:
            if not await self._cancelled(task):
                await self._fail(task, WorkerError("下载已取消"), immediate=True)
        except GuardError as exc:
            await self._fail(task, exc, immediate=True)
        except WorkerError as exc:
            await self._fail(task, exc, immediate=True)
        except TelegramAuthError as exc:
            if self._userbot is not None:
                await self._userbot.invalidate("账号会话失效，请重新运行 animebot-login")
            await self._fail(task, exc, immediate=True)
        except TelegramDownloadError as exc:
            await self._fail(task, exc)
        except QbitError as exc:
            await self._fail(task, exc)
        except Exception as exc:  # noqa: BLE001 - keep the queue alive on unexpected errors
            logger.exception("task %s crashed", task.id)
            await self._fail(task, exc)

    async def _process_http(self, task: Task) -> None:
        assert task.plan is not None
        plan = task.plan
        if self._http is None:
            raise WorkerError("直链下载器未初始化")
        if not plan.http_url:
            raise WorkerError("任务缺少直链地址")
        fallback = Path(urlparse(plan.http_url).path).name or "download.bin"
        name = safe_download_name(plan.file_name or plan.title or fallback, fallback)
        destination = self._download_dir / task.id / name

        task.state = TaskState.DOWNLOADING
        task.downloaded_bytes = 0
        task.total_bytes = plan.file_size
        await self._save(task)
        await self._notify(task, f"⬇️ 开始下载：{_escape(name)}")

        async def on_progress(done: int, total: int) -> None:
            task.downloaded_bytes = done
            task.total_bytes = total or task.total_bytes
            task.progress = min(done / task.total_bytes, 1.0) if task.total_bytes else 0.0
            await self._save(task)
            bucket = int(task.progress * 10)
            if self._last_notified.get(task.id) != bucket:
                self._last_notified[task.id] = bucket
                await self._notify(
                    task,
                    f"⬇️ {task.progress * 100:.1f}% · {_gb(done)}/{_gb(task.total_bytes)}",
                )

        try:
            await self._http.download(
                plan.http_url,
                destination,
                on_progress=on_progress,
                is_cancelled=lambda: self._cancelled(task),
            )
        except HttpDownloadError as exc:
            raise WorkerError(str(exc)) from exc

        task.progress = 1.0
        task.state = TaskState.ORGANIZING
        await self._save(task)
        results = await self._organize_path(task, destination)
        task.state = TaskState.DONE
        task.error = None
        await self._save(task)
        await self._notify(task, _done_text(results))

    async def _organize_path(self, task: Task, path: Path) -> list[OrganizeResult]:
        if self._resolver is not None and task.plan is not None:
            guess = parse_media_name(path.name)
            metadata = await self._resolver.resolve(task.plan.title or guess.title)
            if metadata is not None:
                task.plan.title = metadata.title
                if metadata.year:
                    task.plan.year = metadata.year
                if metadata.season:
                    task.plan.season = metadata.season
                if metadata.episode:
                    task.plan.episode = metadata.episode
                await self._save(task)
        return [self._organizer.organize(path, task.plan)]

    # ── magnet pipeline ──────────────────────────────────────────────

    async def _process_magnet(self, task: Task) -> None:
        assert task.plan is not None
        infohash = task.plan.infohash or ""
        if not infohash or not task.plan.magnet:
            raise WorkerError("磁力链接缺少 infohash")
        await self._qbit.add_magnet(task.plan.magnet)
        try:
            await self._qbit.apply_speed_limit()
        except QbitError as exc:  # non-fatal: rate limit is best effort
            logger.warning("failed to apply qBittorrent speed limit: %s", exc)

        status = await self._wait_for_metadata(task, infohash)
        if status is None:
            raise WorkerError("等待种子元数据超时")
        task.total_bytes = status.size
        task.state = TaskState.DOWNLOADING
        await self._save(task)
        await self._notify(
            task,
            f"⬇️ 开始下载：{_escape(status.name or task.plan.title or infohash)}\n"
            f"大小：{_gb(status.size)} · 上限 5 MB/s",
        )

        status = await self._download_loop(task, infohash, status)
        if status is None:
            return

        task.state = TaskState.ORGANIZING
        task.progress = 1.0
        await self._save(task)
        await self._notify(task, "📂 下载完成，正在整理文件…")

        results = await self._organize(task, status)
        task.state = TaskState.DONE
        task.progress = 1.0
        task.error = None
        await self._save(task)
        await self._notify(task, _done_text(results))

    async def _process_telegram(self, task: Task) -> None:
        assert task.plan is not None
        if self._userbot is None or not self._userbot.available:
            raise WorkerError("userbot 未启动（养号期或未登录），暂时不能下载频道文件")
        if self._downloader is None or self._guard is None:
            raise WorkerError("频道文件下载器未配置")
        plan = task.plan
        if not plan.channel or not plan.message_id:
            raise WorkerError("任务缺少频道或消息 ID")

        client = self._userbot.client
        await self._guard.acquire("read")
        file = await self._downloader.resolve(client, plan.channel, plan.message_id)
        task.total_bytes = file.size
        plan.file_name = file.name
        plan.file_size = file.size
        plan.file_id = file.file_id
        plan.file_unique_id = file.unique_id
        await self._save(task)

        await self._guard.acquire("download", size_mb(file.size))
        task.state = TaskState.DOWNLOADING
        await self._save(task)
        await self._notify(
            task,
            f"⬇️ 开始下载频道文件\n{_escape(file.name)}\n{_gb(file.size)} · 上限 5 MB/s",
        )

        destination = self._download_dir / task.id / safe_download_name(file.name, f"{task.id}.bin")

        async def progress(done: int, total: int) -> None:
            task.downloaded_bytes = done
            task.total_bytes = total or file.size
            task.progress = done / task.total_bytes if task.total_bytes else 0.0
            await self._save(task)
            await self._progress_notify_values(task)

        async def cancelled() -> bool:
            return await self._cancelled(task)

        path = await self._downloader.download(
            client,
            file,
            destination,
            task_id=task.id,
            on_progress=progress,
            is_cancelled=cancelled,
        )
        await self._guard.record("success")

        task.state = TaskState.ORGANIZING
        task.progress = 1.0
        await self._save(task)
        await self._notify(task, "📂 下载完成，正在整理文件…")
        results = [self._organizer.organize(path, plan)]
        task.state = TaskState.DONE
        task.error = None
        await self._save(task)
        await self._notify(task, _done_text(results))

    async def _wait_for_metadata(self, task: Task, infohash: str) -> TorrentStatus | None:
        for _ in range(self._config.metadata_checks):
            if await self._cancelled(task):
                return None
            status = await self._qbit.status(infohash)
            if status is not None and status.size > 0:
                return status
            await self._sleep(self._config.poll_interval)
        return None

    async def _download_loop(
        self, task: Task, infohash: str, status: TorrentStatus
    ) -> TorrentStatus | None:
        stalled_since = time.monotonic()
        last_downloaded = status.downloaded
        while True:
            if await self._cancelled(task):
                await self._delete_torrent(infohash)
                return None
            status = await self._qbit.status(infohash)
            if status is None:
                raise WorkerError("qBittorrent 中找不到该种子")
            if status.is_error:
                raise WorkerError(f"qBittorrent 报错：{status.state}")
            if await self._cancelled(task):
                await self._delete_torrent(infohash)
                return None

            task.downloaded_bytes = status.downloaded
            task.total_bytes = status.size
            task.progress = min(max(status.progress, 0.0), 1.0)
            await self._save(task)
            await self._progress_notify(task, status)

            if status.downloaded > last_downloaded:
                last_downloaded = status.downloaded
                stalled_since = time.monotonic()
            elif time.monotonic() - stalled_since > self._config.stalled_timeout:
                raise WorkerError(f"下载停滞超过 {self._config.stalled_timeout / 60:.0f} 分钟")

            if status.is_complete:
                return status
            await self._sleep(self._config.poll_interval)

    async def _organize(self, task: Task, status: TorrentStatus) -> list[OrganizeResult]:
        if not status.content_path:
            raise WorkerError("qBittorrent 没有返回内容路径")
        root = Path(status.content_path)
        videos = collect_videos(root)
        if not videos:
            raise WorkerError(f"下载内容里没有视频文件：{root}")
        if self._resolver is not None and task.plan is not None:
            guess = parse_media_name(videos[0].name)
            metadata = await self._resolver.resolve(task.plan.title or guess.title)
            if metadata is not None:
                task.plan.title = metadata.title
                if metadata.year:
                    task.plan.year = metadata.year
                if metadata.season:
                    task.plan.season = metadata.season
                if metadata.episode:
                    task.plan.episode = metadata.episode
                await self._save(task)
        results: list[OrganizeResult] = []
        for video in videos:
            results.append(self._organizer.organize(video, task.plan))
        return results

    # ── helpers ──────────────────────────────────────────────────────

    async def _cancelled(self, task: Task) -> bool:
        fresh = await self._db.task_by_id(task.id)
        if fresh is not None and fresh.state is TaskState.CANCELLED:
            task.state = TaskState.CANCELLED
            return True
        return False

    async def _delete_torrent(self, infohash: str) -> None:
        try:
            await self._qbit.delete(infohash, delete_files=False)
        except QbitError as exc:
            logger.warning("failed to remove cancelled torrent %s: %s", infohash, exc)

    async def _fail(self, task: Task, exc: Exception, immediate: bool = False) -> None:
        task.attempts += 1
        task.error = redact(str(exc))[:500]
        if task.attempts >= self._config.max_attempts or immediate:
            task.state = TaskState.FAILED
            await self._save(task)
            await self._notify(task, f"❌ 任务失败：{_escape(task.error)}")
            logger.error("task %s failed: %s", task.id, redact(str(exc)))
            return
        task.state = TaskState.QUEUED
        await self._save(task)
        await self._notify(
            task,
            f"⚠️ 第 {task.attempts} 次尝试失败，稍后重试：{_escape(task.error)}",
        )

    async def _save(self, task: Task) -> None:
        task.updated_at = self._clock.now().isoformat()
        await self._db.save_task(task)

    async def _notify(self, task: Task, text: str) -> None:
        if self._notifier is None or not task.chat_id:
            return
        try:
            message_id = await self._notifier.update(task, text)
        except Exception:  # noqa: BLE001 - notifications must not break downloading
            logger.exception("failed to update status message for task %s", task.id)
            return
        if message_id and message_id != task.status_message_id:
            task.status_message_id = message_id
            await self._db.save_task(task)

    async def _progress_notify_values(self, task: Task) -> None:
        bucket = int(task.progress * 20)
        if self._last_notified.get(task.id) == bucket:
            return
        self._last_notified[task.id] = bucket
        await self._notify(
            task,
            f"⬇️ {task.progress * 100:.1f}% · {_gb(task.downloaded_bytes)}/{_gb(task.total_bytes)}",
        )

    async def _progress_notify(self, task: Task, status: TorrentStatus) -> None:
        bucket = int(task.progress * 10)
        if self._last_notified.get(task.id) == bucket:
            return
        self._last_notified[task.id] = bucket
        await self._notify(
            task,
            f"⬇️ {task.progress * 100:.1f}% · {_gb(status.downloaded)}/{_gb(status.size)} · "
            f"{status.dlspeed / 1024 / 1024:.1f} MB/s · {_eta(status.eta)}",
        )


def _gb(value: int | float) -> str:
    return f"{value / 1024**3:.2f} GB"


def _eta(seconds: int) -> str:
    if seconds <= 0 or seconds >= 8640000:
        return "ETA 未知"
    minutes = math.ceil(seconds / 60)
    if minutes < 60:
        return f"ETA {minutes} 分钟"
    return f"ETA {minutes // 60} 小时 {minutes % 60} 分"


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _done_text(results: list[OrganizeResult]) -> str:
    if not results:
        return "✅ 完成"
    lines = ["✅ 下载完成"]
    for result in results:
        suffix = ""
        if result.unidentified:
            suffix = "（未识别，已放入 _未识别）"
        elif result.cross_device:
            suffix = "（跨盘复制）"
        lines.append(f"· {_escape(result.destination.name)}{suffix}")
    return "\n".join(lines)


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()
