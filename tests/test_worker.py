from __future__ import annotations

from pathlib import Path

import pytest

from animebot.db import Database
from animebot.models import DownloadPlan, Task, TaskKind, TaskState
from animebot.organizer import OrganizeResult
from animebot.qbittorrent import QbitError, TorrentStatus
from animebot.worker import TaskWorker, WorkerConfig

HASH = "a" * 40
MAGNET = f"magnet:?xt=urn:btih:{HASH}&dn=Show"


async def no_sleep(_seconds: float) -> None:
    return None


class FakeHttp:
    async def download(self, url, destination, *, on_progress=None, is_cancelled=None):
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"video")
        if on_progress is not None:
            await on_progress(5, 5)
        return destination


class FakeQbit:
    def __init__(self, statuses: list[TorrentStatus | None] | None = None) -> None:
        self.statuses = list(statuses or [])
        self.added: list[str] = []
        self.deleted: list[str] = []
        self.add_error: Exception | None = None
        self.on_status = None

    async def add_magnet(self, magnet: str) -> None:
        if self.add_error is not None:
            raise self.add_error
        self.added.append(magnet)

    async def status(self, infohash: str) -> TorrentStatus | None:
        status = self.statuses.pop(0) if self.statuses else None
        if self.on_status is not None:
            await self.on_status(status)
        return status

    async def delete(self, infohash: str, delete_files: bool = False) -> None:
        self.deleted.append(infohash)

    async def apply_speed_limit(self) -> None:
        return None


class FakeOrganizer:
    def __init__(self, destination: Path | None = None) -> None:
        self.destination = destination or Path("/media/动漫/Show (2024)/Season 01/Show S01E01.mkv")
        self.calls: list[tuple[Path, DownloadPlan | None]] = []

    def organize(self, src: Path, plan: DownloadPlan | None = None) -> OrganizeResult:
        self.calls.append((src, plan))
        return OrganizeResult(
            destination=self.destination,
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


def plan(**overrides) -> DownloadPlan:
    data = {
        "kind": TaskKind.MAGNET,
        "source_url": MAGNET,
        "title": "Show",
        "magnet": MAGNET,
        "infohash": HASH,
    }
    data.update(overrides)
    return DownloadPlan(**data)


async def add_task(db: Database, task_plan: DownloadPlan | None = None, **overrides) -> Task:
    kind = overrides.pop("kind", TaskKind.MAGNET)
    source = overrides.pop("source_url", MAGNET)
    task = Task(
        id=overrides.pop("id", "task-1"),
        dedupe_key=f"{kind.value}:{HASH}",
        source_url=source,
        kind=kind,
        state=TaskState.QUEUED,
        chat_id=42,
        plan=task_plan if task_plan is not None else plan(),
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
        **overrides,
    )
    await db.add_task(task)
    stored = await db.task_by_id(task.id)
    assert stored is not None
    return stored


def status(
    *,
    name: str = "Show",
    state: str = "downloading",
    progress: float = 0.0,
    size: int = 100 * 1024**2,
    downloaded: int = 0,
    dlspeed: int = 0,
    eta: int = 0,
    content_path: str = "",
) -> TorrentStatus:
    return TorrentStatus(
        hash=HASH,
        name=name,
        state=state,
        progress=progress,
        size=size,
        downloaded=downloaded,
        dlspeed=dlspeed,
        eta=eta,
        content_path=content_path,
        save_path="/downloads/anime",
    )


@pytest.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "state.db")
    await database.connect()
    yield database
    await database.close()


async def test_magnet_success(tmp_path: Path, db: Database) -> None:
    torrent_root = tmp_path / "Show"
    torrent_root.mkdir()
    video = torrent_root / "S01E01.mkv"
    video.write_bytes(b"x")
    qbit = FakeQbit(
        [
            status(state="metaDL", progress=0.0),
            status(
                progress=0.5,
                downloaded=50 * 1024**2,
                dlspeed=5 * 1024**2,
                content_path=str(torrent_root),
            ),
            status(
                state="uploading",
                progress=1.0,
                downloaded=100 * 1024**2,
                content_path=str(torrent_root),
            ),
        ]
    )
    organizer = FakeOrganizer()
    notifier = FakeNotifier()
    worker = TaskWorker(db, qbit, organizer, notifier, sleep=no_sleep)  # type: ignore[arg-type]
    task = await add_task(db)

    await worker.process(task)

    stored = await db.task_by_id(task.id)
    assert stored is not None
    assert stored.state is TaskState.DONE
    assert stored.progress == 1.0
    assert stored.status_message_id
    assert qbit.added == [MAGNET]
    assert [call[0] for call in organizer.calls] == [video]
    assert any("下载完成" in message for message in notifier.messages)


async def test_retries_then_fails(tmp_path: Path, db: Database) -> None:
    qbit = FakeQbit()
    qbit.add_error = QbitError("qB 挂了")
    notifier = FakeNotifier()
    worker = TaskWorker(db, qbit, FakeOrganizer(), notifier, sleep=no_sleep)  # type: ignore[arg-type]
    task = await add_task(db)

    await worker.process(task)
    second = await db.task_by_id(task.id)
    assert second is not None
    assert second.state is TaskState.QUEUED
    assert second.attempts == 1

    await worker.process(second)
    third = await db.task_by_id(task.id)
    assert third is not None
    assert third.state is TaskState.QUEUED
    assert third.attempts == 2

    await worker.process(third)
    final = await db.task_by_id(task.id)
    assert final is not None
    assert final.state is TaskState.FAILED
    assert final.attempts == 3
    assert any("第 2 次尝试失败" in message for message in notifier.messages)


async def test_metadata_timeout(tmp_path: Path, db: Database) -> None:
    qbit = FakeQbit([None, None])
    worker = TaskWorker(
        db,
        qbit,
        FakeOrganizer(),
        FakeNotifier(),
        config=WorkerConfig(metadata_checks=2, poll_interval=0),
        sleep=no_sleep,  # type: ignore[arg-type]
    )
    task = await add_task(db)

    await worker.process(task)

    stored = await db.task_by_id(task.id)
    assert stored is not None
    assert stored.state is TaskState.FAILED
    assert stored.error is not None and "元数据" in stored.error


async def test_cancel_removes_torrent(tmp_path: Path, db: Database) -> None:
    qbit = FakeQbit([status(state="metaDL"), status(progress=0.1)])
    notifier = FakeNotifier()
    worker = TaskWorker(db, qbit, FakeOrganizer(), notifier, sleep=no_sleep)  # type: ignore[arg-type]
    task = await add_task(db)

    async def cancel(_status: TorrentStatus | None) -> None:
        fresh = await db.task_by_id(task.id)
        assert fresh is not None
        fresh.state = TaskState.CANCELLED
        await db.save_task(fresh)

    qbit.on_status = cancel
    await worker.process(task)

    stored = await db.task_by_id(task.id)
    assert stored is not None
    assert stored.state is TaskState.CANCELLED
    assert qbit.deleted == [HASH]


async def test_complete_without_video_fails(tmp_path: Path, db: Database) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    qbit = FakeQbit(
        [
            status(state="metaDL"),
            status(state="uploading", progress=1.0, content_path=str(empty)),
        ]
    )
    worker = TaskWorker(db, qbit, FakeOrganizer(), FakeNotifier(), sleep=no_sleep)  # type: ignore[arg-type]
    task = await add_task(db)

    await worker.process(task)

    stored = await db.task_by_id(task.id)
    assert stored is not None
    assert stored.state is TaskState.FAILED
    assert stored.error is not None and "没有视频文件" in stored.error


async def test_http_without_downloader_fails_immediately(tmp_path: Path, db: Database) -> None:
    task_plan = plan(
        kind=TaskKind.HTTP, magnet=None, infohash=None, http_url="https://example.com/a.mkv"
    )
    qbit = FakeQbit()
    worker = TaskWorker(db, qbit, FakeOrganizer(), FakeNotifier(), sleep=no_sleep)  # type: ignore[arg-type]
    task = await add_task(db, task_plan, kind=TaskKind.HTTP)

    await worker.process(task)

    stored = await db.task_by_id(task.id)
    assert stored is not None
    assert stored.state is TaskState.FAILED
    assert stored.error is not None and "直链下载器" in stored.error


async def test_http_success(db: Database, tmp_path: Path) -> None:
    task_plan = plan(
        kind=TaskKind.HTTP,
        magnet=None,
        infohash=None,
        http_url="https://example.com/a.mkv",
    )
    organizer = FakeOrganizer()
    worker = TaskWorker(
        db,
        FakeQbit(),  # type: ignore[arg-type]
        organizer,
        FakeNotifier(),
        sleep=no_sleep,
        download_dir=tmp_path / "downloads",
        http_downloader=FakeHttp(),  # type: ignore[arg-type]
    )
    task = await add_task(db, task_plan, kind=TaskKind.HTTP, source_url="https://example.com/a.mkv")

    await worker.process(task)

    stored = await db.task_by_id(task.id)
    assert stored is not None
    assert stored.state is TaskState.DONE
    assert stored.progress == 1.0
    assert organizer.calls and organizer.calls[0][0].read_bytes() == b"video"
