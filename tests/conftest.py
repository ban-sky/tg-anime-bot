from __future__ import annotations

from datetime import UTC, date

import pytest
import pytest_asyncio

from animebot.clock import FakeClock
from animebot.config import Settings
from animebot.db import Database


def make_settings(**overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "bot_token": "123456:TEST",
        "admin_user_id": 10001,
        "account_created_at": date(2026, 1, 1),
        "quota_tz": "UTC",
        "_env_file": None,
    }
    defaults.update(overrides)
    return Settings(**defaults)


@pytest_asyncio.fixture
async def db(tmp_path):
    database = Database(tmp_path / "animebot.db")
    await database.connect()
    yield database
    await database.close()


@pytest.fixture
def clock() -> FakeClock:
    from datetime import datetime

    return FakeClock(datetime(2026, 1, 20, 12, 0, tzinfo=UTC))
