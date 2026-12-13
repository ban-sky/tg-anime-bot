from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from animebot.clock import Clock
from animebot.config import Settings
from animebot.db import Database
from animebot.models import GuardHealth, Phase

logger = logging.getLogger(__name__)


class GuardError(Exception):
    """Base error for every gate denial; message is safe to show to the admin."""


class QuotaExceeded(GuardError):
    pass


class FileTooLarge(QuotaExceeded):
    pass


class CooldownActive(GuardError):
    pass


class AccountDisabled(GuardError):
    pass


class QuotaNotConfigured(GuardError):
    pass


@dataclass(frozen=True, slots=True)
class PhaseLimit:
    reads_per_day: int
    downloads_per_day: int
    max_file_mb: int
    label: str


PHASE_LIMITS: dict[Phase, PhaseLimit] = {
    Phase.QUIET: PhaseLimit(0, 0, 0, "养号期"),
    Phase.TRIAL: PhaseLimit(3, 1, 200, "试跑期"),
    Phase.NORMAL: PhaseLimit(5, 5, 2048, "正式期"),
}

QUIET_DAYS = 14
TRIAL_DAYS = 14


def phase_for(today: date, created: date) -> tuple[Phase, int]:
    """Return the phase and the 1-based day index of the account."""
    day_index = (today - created).days + 1
    if day_index < 1:
        return Phase.QUIET, 1
    if day_index <= QUIET_DAYS:
        return Phase.QUIET, day_index
    if day_index <= QUIET_DAYS + TRIAL_DAYS:
        return Phase.TRIAL, day_index
    return Phase.NORMAL, day_index


class AccountGuard:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        clock: Clock,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._clock = clock
        self._sleep = sleep or asyncio.sleep
        self._gate = asyncio.Lock()
        self._notifier: Callable[[str], Awaitable[None]] | None = None

    # ── public API ───────────────────────────────────────────────────

    def set_notifier(self, notifier: Callable[[str], Awaitable[None]] | None) -> None:
        self._notifier = notifier

    def phase(self) -> Phase:
        created = self._settings.account_created_at
        if created is None:
            return Phase.QUIET
        phase, _ = phase_for(self._clock.today(self._settings.quota_tz), created)
        return phase

    def day_index(self) -> int:
        created = self._settings.account_created_at
        if created is None:
            return 0
        _, index = phase_for(self._clock.today(self._settings.quota_tz), created)
        return index

    async def acquire(self, kind: str, size_mb: int = 0) -> None:
        """Reserve one read or download slot. Raises GuardError when denied."""
        if not self._settings.account_enabled:
            raise AccountDisabled("小号已停用（ACCOUNT_ENABLED=false），请管理员重新登录后再开启。")
        if self._settings.account_created_at is None:
            raise QuotaNotConfigured("未设置 ACCOUNT_CREATED_AT，无法计算养号阶段，请先补齐 .env。")
        if kind not in ("read", "download"):
            raise ValueError(f"unknown guard kind: {kind}")

        async with self._gate:
            now = self._clock.now()
            cooldown = await self._db.active_cooldown(now.isoformat())
            if cooldown:
                until, reason = cooldown
                raise CooldownActive(self._cooldown_text(until, reason))

            phase = self.phase()
            limit = PHASE_LIMITS[phase]
            day = self._clock.today(self._settings.quota_tz).isoformat()

            if kind == "read":
                used_reads = await self._db.count_guard(day, "read")
                self._check_count(phase, limit.reads_per_day, used_reads, "读取")
            else:
                used_downloads = await self._db.count_guard(day, "download")
                self._check_count(phase, limit.downloads_per_day, used_downloads, "下载")
                if limit.max_file_mb and size_mb > limit.max_file_mb:
                    hint = ""
                    if limit.max_file_mb >= 2048:
                        hint = " 超过 2GB 的 Telegram 文件无法下载，请改用磁力链接。"
                    raise FileTooLarge(
                        f"文件 {size_mb}MB 超过 {limit.label}单文件上限 "
                        f"{limit.max_file_mb}MB。{hint}"
                    )
                used = await self._db.traffic_bytes(day)
                limit_bytes = int(self._settings.daily_bytes_limit_gb * 1024**3)
                if used >= limit_bytes:
                    raise QuotaExceeded(
                        f"今日流量已用 {_gb(used)}GB，达到 "
                        f"{self._settings.daily_bytes_limit_gb:g}GB 上限，明天再试。"
                    )

            await self._enforce_interval()
            now = self._clock.now()
            day = self._clock.today(self._settings.quota_tz).isoformat()
            await self._db.add_guard_event(
                day, now.isoformat(), kind, "acquired", f"size_mb={size_mb}"
            )

    async def record(self, event: str, reason: str = "") -> bool:
        """Record a call outcome; returns True when a cooldown was entered."""
        now = self._clock.now()
        day = self._clock.today(self._settings.quota_tz).isoformat()
        await self._db.add_guard_event(day, now.isoformat(), "call", event, reason)

        if event in ("success", "ok"):
            await self._db.set_meta("failure_streak", "0")
            return False

        if event == "floodwait":
            seconds = _parse_seconds(reason)
            if seconds > 3600:
                await self._enter_cooldown(
                    now, timedelta(hours=24), f"FloodWait {seconds}s 超过 1 小时", notify=True
                )
                return True
            return False

        if event in ("failure", "error", "auth_error"):
            streak = int(await self._db.get_meta("failure_streak") or "0") + 1
            await self._db.set_meta("failure_streak", str(streak))
            if streak >= 3:
                await self._db.set_meta("failure_streak", "0")
                await self._enter_cooldown(
                    now,
                    timedelta(hours=24),
                    f"连续 {streak} 次失败：{reason or event}",
                    notify=True,
                )
                return True
        return False

    async def enter_cooldown(self, hours: float, reason: str) -> None:
        await self._enter_cooldown(self._clock.now(), timedelta(hours=hours), reason, notify=True)

    async def health(self) -> GuardHealth:
        now = self._clock.now()
        day = self._clock.today(self._settings.quota_tz).isoformat()
        cooldown = await self._db.active_cooldown(now.isoformat())
        until = _parse_dt(cooldown[0]) if cooldown else None
        return GuardHealth(
            enabled=self._settings.account_enabled,
            phase=self.phase(),
            day_index=self.day_index(),
            reads_today=await self._db.count_guard(day, "read"),
            downloads_today=await self._db.count_guard(day, "download"),
            bytes_today=await self._db.traffic_bytes(day),
            consecutive_failures=int(await self._db.get_meta("failure_streak") or "0"),
            cooldown_until=until,
            cooldown_reason=cooldown[1] if cooldown else None,
        )

    def status_line(self) -> str:
        phase = self.phase()
        if self._settings.account_created_at is None:
            return "⚠️ 未设置 ACCOUNT_CREATED_AT"
        if phase is Phase.QUIET:
            return f"🌱 养号期 第 {self.day_index()}/{QUIET_DAYS} 天"
        if phase is Phase.TRIAL:
            return f"🧪 试跑期 第 {self.day_index() - QUIET_DAYS}/{TRIAL_DAYS} 天"
        return "🚀 正式期"

    # ── internals ────────────────────────────────────────────────────

    def _check_count(self, phase: Phase, limit: int, used: int, label: str) -> None:
        if limit <= 0:
            raise QuotaExceeded(
                f"当前处于{PHASE_LIMITS[phase].label}（第 {self.day_index()}/{QUIET_DAYS} 天），"
                f"账号静养中，暂不允许{label}。"
            )
        if used >= limit:
            raise QuotaExceeded(f"今日{label}次数已用完（{used}/{limit}），明天再试。")

    async def _enforce_interval(self) -> None:
        interval = self._settings.min_request_interval_sec
        if interval <= 0:
            return
        last = await self._db.last_guard_ts()
        if not last:
            return
        last_dt = _parse_dt(last)
        if last_dt is None:
            return
        elapsed = (self._clock.now() - last_dt).total_seconds()
        if elapsed < interval:
            await self._sleep(interval - elapsed)

    async def _enter_cooldown(
        self, now: datetime, delta: timedelta, reason: str, notify: bool
    ) -> None:
        until = now + delta
        await self._db.set_cooldown(until.isoformat(), reason)
        await self._db.add_guard_event(
            self._clock.today(self._settings.quota_tz).isoformat(),
            now.isoformat(),
            "cooldown",
            "entered",
            ("notify:" if notify else "") + reason,
        )
        if notify and self._notifier is not None:
            try:
                await self._notifier(self._cooldown_text(until.isoformat(), reason))
            except Exception:  # noqa: BLE001 - a failed notification must not break the gate
                logger.exception("failed to deliver cooldown notification")

    def _cooldown_text(self, until_iso: str, reason: str) -> str:
        until = _parse_dt(until_iso)
        when = (
            until.astimezone(ZoneInfo(self._settings.quota_tz)).strftime("%m-%d %H:%M")
            if until
            else until_iso
        )
        return f"账号冷却中（至 {when}）：{reason}"


def _gb(nbytes: int) -> str:
    return f"{nbytes / 1024**3:.2f}"


def _parse_dt(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _parse_seconds(reason: str) -> int:
    digits = "".join(ch for ch in reason if ch.isdigit())
    return int(digits) if digits else 0
