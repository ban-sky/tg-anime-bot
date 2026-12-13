from __future__ import annotations

from datetime import UTC, datetime

from animebot.clock import FakeClock
from animebot.db import Database
from animebot.guard import AccountGuard
from animebot.models import DownloadPlan, Task, TaskKind, TaskState
from animebot.telegram import TelegramAuthError
from animebot.userbot import UserbotClient
from animebot.worker import TaskWorker
from tests.conftest import make_settings


class FakeUserbot:
    def __init__(self) -> None:
        self.available = True
        self.invalidated = False
        self.reason: str | None = None
        self.client = object()

    async def invalidate(self, reason: str) -> None:
        self.invalidated = True
        self.available = False
        self.reason = reason


class FakeDownloader:
    async def resolve(self, client, channel: str, message_id: int):
        raise TelegramAuthError("读取频道消息失败：账号会话失效，请运行 animebot-login")

    async def download(self, *args, **kwargs):
        raise AssertionError("resolve should fail first")


class FakeQbit:
    async def add_magnet(self, magnet: str) -> None:
        return None


class FakeOrganizer:
    def organize(self, *args, **kwargs):
        raise AssertionError("should not organize")


class FakeNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    async def update(self, task: Task, text: str) -> int:
        self.messages.append(text)
        return len(self.messages)


async def test_auth_error_invalidates_userbot(tmp_path, db: Database, clock: FakeClock) -> None:
    guard = AccountGuard(db, make_settings(), clock)
    task = Task(
        id="task-auth",
        dedupe_key="tg:auth",
        source_url="https://t.me/chan/7",
        kind=TaskKind.TELEGRAM_FILE,
        plan=DownloadPlan(kind=TaskKind.TELEGRAM_FILE, channel="chan", message_id=7),
        state=TaskState.QUEUED,
        chat_id=42,
        created_at=datetime.now(UTC).isoformat(),
        updated_at=datetime.now(UTC).isoformat(),
    )
    await db.add_task(task)
    stored = await db.task_by_id(task.id)
    assert stored is not None

    userbot = FakeUserbot()
    worker = TaskWorker(
        db,
        FakeQbit(),  # type: ignore[arg-type]
        FakeOrganizer(),  # type: ignore[arg-type]
        FakeNotifier(),
        userbot=userbot,  # type: ignore[arg-type]
        downloader=FakeDownloader(),  # type: ignore[arg-type]
        guard=guard,
        sleep=_noop,
    )
    await worker.process(stored)

    final = await db.task_by_id(task.id)
    assert final is not None
    assert final.state is TaskState.FAILED
    assert userbot.invalidated
    assert userbot.reason is not None and "animebot-login" in userbot.reason
    assert final.attempts == 1


async def _noop(_seconds: float) -> None:
    return None


async def test_invalidate_disables_userbot(db: Database, clock: FakeClock) -> None:
    guard = AccountGuard(db, make_settings(), clock)
    client = UserbotClient(make_settings(), guard)
    await client.invalidate("会话失效")
    assert client.available is False
    assert client.reason == "会话失效"


async def test_cooldown_notifies_admin(db: Database, clock: FakeClock) -> None:
    guard = AccountGuard(db, make_settings(), clock)
    messages: list[str] = []

    async def notify(text: str) -> None:
        messages.append(text)

    guard.set_notifier(notify)
    await guard.enter_cooldown(24, "连续失败 3 次")
    assert messages and "冷却" in messages[0]
