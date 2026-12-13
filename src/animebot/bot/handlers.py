from __future__ import annotations

import hashlib
import html
import logging
import uuid
from datetime import UTC, datetime

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from animebot.db import Database
from animebot.guard import AccountGuard
from animebot.models import ACTIVE_STATES, DownloadPlan, Task, TaskKind, TaskState
from animebot.parser import (
    ChannelRef,
    ParseError,
    looks_like_direct_link,
    looks_like_magnet,
    magnet_dedupe_key,
    parse_channel_ref,
    parse_direct_link,
    parse_magnet,
)

logger = logging.getLogger(__name__)
router = Router(name="admin")

HELP_TEXT = (
    "<b>用法</b>\n"
    "· 发送磁力链接 → 加入下载队列\n"
    "· 发送 HTTP(S) 直链 → 加入下载队列（仅匿名直链）\n"
    "· 发送公开频道帖子链接 → 识别后加入队列（需 userbot 在线）\n\n"
    "命令：/status 队列 · /health 账号状态 · /cancel &lt;id&gt; 取消 · /retry &lt;id&gt; 重试"
)


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer("动漫下载 Bot 已就绪。\n\n" + HELP_TEXT)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(HELP_TEXT)


@router.message(Command("status"))
async def cmd_status(message: Message, db: Database) -> None:
    tasks = await db.list_tasks(states=ACTIVE_STATES, limit=10)
    if not tasks:
        await message.answer("队列为空。")
        return
    lines = ["<b>当前任务</b>"]
    for task in tasks:
        title = _title(task)
        lines.append(
            f"<code>{task.id}</code> {task.state.value} {task.progress * 100:.1f}% · "
            f"{html.escape(title)}"
        )
    await message.answer("\n".join(lines))


@router.message(Command("health"))
async def cmd_health(message: Message, guard: AccountGuard) -> None:
    health = await guard.health()
    cooldown = "-"
    if health.cooldown_until:
        cooldown = f"{health.cooldown_until:%m-%d %H:%M}（{health.cooldown_reason}）"
    await message.answer(
        "<b>账号状态</b>\n"
        f"阶段：{guard.status_line()}\n"
        f"今日读取：{health.reads_today} · 今日下载：{health.downloads_today}\n"
        f"今日流量：{health.bytes_today / 1024**3:.2f} GB\n"
        f"连续失败：{health.consecutive_failures} · 冷却至：{html.escape(cooldown)}\n"
        f"userbot：{'启用' if health.enabled else '停用'}"
    )


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, db: Database) -> None:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("用法：/cancel &lt;任务ID&gt;（任务ID 见 /status）")
        return
    task = await db.task_by_id(parts[1].strip())
    if task is None:
        await message.answer("没有这个任务。")
        return
    if task.state in (TaskState.DONE, TaskState.FAILED, TaskState.CANCELLED):
        await message.answer(f"任务已结束（{task.state.value}），无需取消。")
        return
    task.state = TaskState.CANCELLED
    await db.save_task(task)
    await message.answer(f"已取消 <code>{task.id}</code>。")


@router.message(Command("retry"))
async def cmd_retry(message: Message, db: Database) -> None:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("用法：/retry &lt;任务ID&gt;（仅失败或已取消的任务）")
        return
    task = await db.task_by_id(parts[1].strip())
    if task is None:
        await message.answer("没有这个任务。")
        return
    if task.state not in (TaskState.FAILED, TaskState.CANCELLED):
        await message.answer(f"任务当前是 {task.state.value}，只有失败/已取消的任务能重试。")
        return
    task.state = TaskState.QUEUED
    task.error = None
    task.attempts = 0
    task.progress = 0.0
    task.downloaded_bytes = 0
    await db.save_task(task)
    await message.answer(f"🔁 已重新排队 <code>{task.id}</code>。")


@router.message()
async def on_text(message: Message, db: Database) -> None:
    text = (message.text or "").strip()
    if not text:
        return

    try:
        if looks_like_magnet(text):
            await _queue_magnet(message, db, text)
        elif looks_like_direct_link(text):
            await _queue_direct(message, db, text)
        else:
            ref = parse_channel_ref(text)
            await _queue_channel(message, db, ref)
    except ParseError as exc:
        await message.answer(f"⚠️ {html.escape(str(exc))}")
    except Exception:
        logger.exception("failed to handle message")
        await message.answer("处理失败，已记录日志。")


async def _queue_magnet(message: Message, db: Database, text: str) -> None:
    info = parse_magnet(text)
    dedupe = magnet_dedupe_key(info.infohash)
    plan = DownloadPlan(
        kind=TaskKind.MAGNET,
        source_url=info.magnet,
        magnet=info.magnet,
        infohash=info.infohash,
        title=info.display_name,
    )
    task = _new_task(plan, dedupe, message)
    created = await db.add_task(task)
    if not created:
        await message.answer("这个种子已经在队列里了。")
        return
    await message.answer(
        f"🧲 已入队 <code>{task.id}</code>\n"
        f"名称：{html.escape(info.display_name or info.infohash[:12])}"
    )


async def _queue_direct(message: Message, db: Database, text: str) -> None:
    url = parse_direct_link(text)
    dedupe = "direct:" + hashlib.sha256(url.encode()).hexdigest()[:16]
    plan = DownloadPlan(kind=TaskKind.HTTP, source_url=url, http_url=url)
    task = _new_task(plan, dedupe, message)
    created = await db.add_task(task)
    if not created:
        await message.answer("这个直链已经在队列里了。")
        return
    await message.answer(f"🔗 已入队 <code>{task.id}</code>")


async def _queue_channel(message: Message, db: Database, ref: ChannelRef) -> None:
    plan = DownloadPlan(
        kind=TaskKind.TELEGRAM_FILE,
        source_url=f"https://t.me/{ref.channel}/{ref.message_id}",
        channel=ref.channel,
        message_id=ref.message_id,
        season=ref.season,
        episode=ref.episode,
    )
    dedupe = f"tg:{ref.channel}/{ref.message_id}"
    task = _new_task(plan, dedupe, message)
    created = await db.add_task(task)
    if not created:
        await message.answer("这个帖子已经在队列里了。")
        return
    await message.answer(
        f"📺 已识别帖子 <code>{task.id}</code>\n"
        f"频道：{html.escape(ref.channel)} · 消息：{ref.message_id}\n"
        "userbot 接入后会自动读取文件并下载。"
    )


def _new_task(plan: DownloadPlan, dedupe: str, message: Message) -> Task:
    now = datetime.now(UTC).isoformat()
    return Task(
        id=uuid.uuid4().hex[:12],
        dedupe_key=dedupe,
        source_url=plan.source_url,
        kind=plan.kind,
        state=TaskState.QUEUED,
        chat_id=message.chat.id,
        plan=plan,
        created_at=now,
        updated_at=now,
    )


def _title(task: Task) -> str:
    if task.plan and task.plan.title:
        return task.plan.title
    return task.source_url[:60] or task.id
