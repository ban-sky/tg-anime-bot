from __future__ import annotations

from pathlib import Path

import pytest

from animebot.clock import FakeClock
from animebot.db import Database
from animebot.guard import AccountGuard
from animebot.models import DownloadPlan, Task, TaskKind, TaskState
from animebot.organizer import OrganizeResult
from animebot.telegram import TelegramFile
from animebot.worker import TaskWorker
from tests.conftest import make_settings

MB = 1024**2


async def no_sleep(_seconds: float) -> None:
    return None


class FakeQbit:
    async def add_magnet(self, magnet: str) -> None: ...

    async def status(self, infohash: str): ...


class FakeUserbot:
    def __init__(self, available: bool = True) -> None:
        self.available = available
        self.client = object()


class FakeDownloader:
    def __init__(self, file: TelegramFile) -> None:
        self.file = file
        self.downloaded: list[Path] = []

    async def resolve(self, client, channel: str, message_id: int) -> TelegramFile:
        return self.file

    async def download(self, client, file, destination: Path, **kwargs) -> Path:
        self.downloaded.append(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        on_progress = kwargs.get("on_progress")
        if on_progress is not None:
            await on_progress(file.size // 2, file.size)
            await on_progress(file.size, file.size)
        destination.write_bytes(b"video")  # noqa: ASYNC240
        return destination


class FakeOrganizer:
    def __init__(self) -> None:
        self.calls: list[Path] = []

    def organize(self, src: Path, plan=None) -> OrganizeResult:
        self.calls.append(src)
        return OrganizeResult(
            destination=Path("/media/Show/Show S01E01.mkv"),
            hardlinked=True,
            cross_device=False,
            unidentified=False,
            episode=1,
        )


class FakeNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    async def update(self, task: Task, text: str) -> int:
        self.messages.append(text)
        return len(self.messages)


def telegram_task(plan: DownloadPlan | None = None) -> Task:
    plan = plan or DownloadPlan(
        kind=TaskKind.TELEGRAM_FILE,
        source_url="https://t.me/anime_channel/42",
        title="Show",
        channel="anime_channel",
        message_id=42,
    )
    return Task(
        id="tg-1",
        dedupe_key="telegram:anime_channel:42",
        source_url=plan.source_url,
        kind=TaskKind.TELEGRAM_FILE,
        state=TaskState.QUEUED,
        chat_id=7,
        plan=plan,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )


@pytest.fixture
async def normal_guard(db: Database, clock: FakeClock):
    settings = make_settings(account_created_at=clock.now().date().replace(year=2025))
    return AccountGuard(db, settings, clock)


async def test_telegram_download_records_quota(
    db: Database, clock: FakeClock, normal_guard: AccountGuard, tmp_path: Path
) -> None:
    task = telegram_task()
    await db.add_task(task)
    stored = await db.task_by_id(task.id)
    assert stored is not None
    downloader = FakeDownloader(TelegramFile(name="Show S01E01.mkv", size=100 * MB))
    organizer = FakeOrganizer()
    notifier = FakeNotifier()
    worker = TaskWorker(
        db,
        FakeQbit(),  # type: ignore[arg-type]
        organizer,  # type: ignore[arg-type]
        notifier,
        sleep=no_sleep,  # type: ignore[arg-type]
        userbot=FakeUserbot(),  # type: ignore[arg-type]
        downloader=downloader,  # type: ignore[arg-type]
        guard=normal_guard,
        download_dir=tmp_path / "downloads",
    )

    await worker.process(stored)

    final = await db.task_by_id(task.id)
    assert final is not None
    assert final.state is TaskState.DONE
    assert final.plan is not None and final.plan.file_name == "Show S01E01.mkv"
    assert organizer.calls == [downloader.downloaded[0]]
    health = await normal_guard.health()
    assert health.reads_today == 1
    assert health.downloads_today == 1
    assert any("下载完成" in message for message in notifier.messages)


async def test_telegram_file_too_large(
    db: Database, clock: FakeClock, normal_guard: AccountGuard, tmp_path: Path
) -> None:
    task = telegram_task()
    await db.add_task(task)
    stored = await db.task_by_id(task.id)
    assert stored is not None
    downloader = FakeDownloader(TelegramFile(name="huge.mkv", size=3000 * MB))
    worker = TaskWorker(
        db,
        FakeQbit(),  # type: ignore[arg-type]
        FakeOrganizer(),  # type: ignore[arg-type]
        FakeNotifier(),
        sleep=no_sleep,  # type: ignore[arg-type]
        userbot=FakeUserbot(),  # type: ignore[arg-type]
        downloader=downloader,  # type: ignore[arg-type]
        guard=normal_guard,
        download_dir=tmp_path / "downloads",
    )

    await worker.process(stored)

    final = await db.task_by_id(task.id)
    assert final is not None
    assert final.state is TaskState.FAILED
    assert final.error is not None and "2048" in final.error


async def test_telegram_needs_running_userbot(
    db: Database, clock: FakeClock, normal_guard: AccountGuard, tmp_path: Path
) -> None:
    task = telegram_task()
    await db.add_task(task)
    stored = await db.task_by_id(task.id)
    assert stored is not None
    worker = TaskWorker(
        db,
        FakeQbit(),  # type: ignore[arg-type]
        FakeOrganizer(),  # type: ignore[arg-type]
        FakeNotifier(),
        sleep=no_sleep,  # type: ignore[arg-type]
        userbot=FakeUserbot(available=False),  # type: ignore[arg-type]
        downloader=FakeDownloader(TelegramFile(name="a.mkv", size=MB)),  # type: ignore[arg-type]
        guard=normal_guard,
        download_dir=tmp_path / "downloads",
    )

    await worker.process(stored)

    final = await db.task_by_id(task.id)
    assert final is not None
    assert final.state is TaskState.FAILED
    assert final.error is not None and "userbot 未启动" in final.error
