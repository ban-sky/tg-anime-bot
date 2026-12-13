from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from animebot.clock import FakeClock
from animebot.db import Database
from animebot.guard import (
    AccountDisabled,
    AccountGuard,
    CooldownActive,
    FileTooLarge,
    QuotaExceeded,
    QuotaNotConfigured,
    phase_for,
)
from animebot.models import Phase
from tests.conftest import make_settings


def at(y: int, m: int, d: int, hour: int = 12) -> FakeClock:
    return FakeClock(datetime(y, m, d, hour, tzinfo=UTC))


@pytest.mark.parametrize(
    ("today", "phase", "index"),
    [
        (date(2026, 1, 1), Phase.QUIET, 1),
        (date(2026, 1, 14), Phase.QUIET, 14),
        (date(2026, 1, 15), Phase.TRIAL, 15),
        (date(2026, 1, 28), Phase.TRIAL, 28),
        (date(2026, 1, 29), Phase.NORMAL, 29),
    ],
)
def test_phase_boundaries(today: date, phase: Phase, index: int) -> None:
    assert phase_for(today, date(2026, 1, 1)) == (phase, index)


async def test_quiet_blocks_everything(db: Database) -> None:
    guard = AccountGuard(db, make_settings(), at(2026, 1, 5))
    with pytest.raises(QuotaExceeded, match="养号期"):
        await guard.acquire("read")
    with pytest.raises(QuotaExceeded, match="养号期"):
        await guard.acquire("download", size_mb=10)


async def test_trial_limits(db: Database) -> None:
    guard = AccountGuard(db, make_settings(), at(2026, 1, 20))
    for _ in range(3):
        await guard.acquire("read")
    with pytest.raises(QuotaExceeded, match="读取次数已用完"):
        await guard.acquire("read")

    with pytest.raises(FileTooLarge, match="超过"):
        await guard.acquire("download", size_mb=201)
    await guard.acquire("download", size_mb=200)
    with pytest.raises(QuotaExceeded, match="下载次数已用完"):
        await guard.acquire("download", size_mb=10)


async def test_normal_size_limit(db: Database) -> None:
    guard = AccountGuard(db, make_settings(), at(2026, 1, 30))
    await guard.acquire("download", size_mb=2048)
    with pytest.raises(FileTooLarge):
        await guard.acquire("download", size_mb=2049)


async def test_daily_traffic_limit(db: Database) -> None:
    guard = AccountGuard(db, make_settings(), at(2026, 1, 30))
    day = "2026-01-30"
    await db.add_traffic(day, 15 * 1024**3)
    with pytest.raises(QuotaExceeded, match="流量已用"):
        await guard.acquire("download", size_mb=10)


async def test_cooldown_after_three_failures(db: Database) -> None:
    clock = at(2026, 1, 30)
    guard = AccountGuard(db, make_settings(), clock)
    assert await guard.record("failure", "rpc timeout") is False
    assert await guard.record("failure", "rpc timeout") is False
    assert await guard.record("failure", "rpc timeout") is True

    with pytest.raises(CooldownActive, match="冷却"):
        await guard.acquire("read")

    clock.advance(hours=24, seconds=1)
    await guard.acquire("read")


async def test_floodwait_over_one_hour_cools_down(db: Database) -> None:
    guard = AccountGuard(db, make_settings(), at(2026, 1, 30))
    assert await guard.record("floodwait", "seconds=1200") is False
    assert await guard.record("floodwait", "seconds=7200") is True
    with pytest.raises(CooldownActive):
        await guard.acquire("read")


async def test_disabled_account(db: Database) -> None:
    guard = AccountGuard(db, make_settings(account_enabled=False), at(2026, 1, 30))
    with pytest.raises(AccountDisabled):
        await guard.acquire("read")


async def test_missing_created_at(db: Database) -> None:
    guard = AccountGuard(db, make_settings(account_created_at=None), at(2026, 1, 30))
    with pytest.raises(QuotaNotConfigured):
        await guard.acquire("read")


async def test_counters_persist_across_restart(db: Database, tmp_path) -> None:
    clock = at(2026, 1, 20)
    guard = AccountGuard(db, make_settings(), clock)
    await guard.acquire("read")
    await db.close()

    reopened = Database(tmp_path / "animebot.db")
    await reopened.connect()
    guard2 = AccountGuard(reopened, make_settings(), clock)
    health = await guard2.health()
    assert health.reads_today == 1
    await guard2.acquire("read")
    assert (await guard2.health()).reads_today == 2
    await reopened.close()


async def test_request_interval_sleeps(db: Database, clock: FakeClock) -> None:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    guard = AccountGuard(db, make_settings(), clock, sleep=fake_sleep)
    await guard.acquire("read")
    await guard.acquire("read")
    assert sleeps and sleeps[0] == pytest.approx(2.0)


async def test_health_snapshot(db: Database) -> None:
    guard = AccountGuard(db, make_settings(), at(2026, 1, 20))
    await guard.acquire("read")
    await db.add_traffic("2026-01-20", 1024**3)
    health = await guard.health()
    assert health.phase is Phase.TRIAL
    assert health.day_index == 20
    assert health.reads_today == 1
    assert health.bytes_today == 1024**3
    assert health.cooldown_until is None


async def test_cooldown_until_is_reported(db: Database) -> None:
    clock = at(2026, 1, 30)
    guard = AccountGuard(db, make_settings(), clock)
    await guard.enter_cooldown(1, "manual")
    health = await guard.health()
    assert health.cooldown_until == clock.now() + timedelta(hours=1)
    assert health.cooldown_reason == "manual"
