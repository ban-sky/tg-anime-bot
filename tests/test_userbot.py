from __future__ import annotations

from datetime import timedelta

from telethon.network import ConnectionTcpFull, ConnectionTcpMTProxyRandomizedIntermediate

from animebot.db import Database
from animebot.guard import AccountGuard
from animebot.userbot import UserbotClient, build_proxy
from tests.conftest import make_settings


async def test_quiet_phase_does_not_start(db: Database, clock):
    base = clock.now().date() - timedelta(days=3)
    settings = make_settings(account_created_at=base, telegram_api_id=123, telegram_api_hash="abc")
    userbot = UserbotClient(settings, AccountGuard(db, settings, clock))
    assert userbot.readiness()[0] is False
    assert "养号期" in userbot.readiness()[1]
    assert await userbot.start() is False
    assert userbot.reason is not None and "养号期" in userbot.reason


async def test_missing_api_credentials(db: Database, clock):
    settings = make_settings(account_created_at=clock.now().date() - timedelta(days=40))
    userbot = UserbotClient(settings, AccountGuard(db, settings, clock))
    ok, reason = userbot.readiness()
    assert ok is False
    assert "TELEGRAM_API_ID" in reason


def test_proxy_none():
    settings = make_settings()
    proxy, connection = build_proxy(settings)
    assert proxy is None
    assert connection is ConnectionTcpFull


def test_proxy_socks5():
    settings = make_settings(
        mt_proxy_type="socks5",
        mt_proxy_host="127.0.0.1",
        mt_proxy_port=1080,
        mt_proxy_user="u",
        mt_proxy_pass="p",
    )
    proxy, connection = build_proxy(settings)
    assert connection is ConnectionTcpFull
    assert proxy["proxy_type"] == "socks5"
    assert proxy["addr"] == "127.0.0.1"
    assert proxy["port"] == 1080
    assert proxy["username"] == "u"
    assert proxy["password"] == "p"
    assert proxy["rdns"] is True


def test_proxy_mtproxy():
    settings = make_settings(
        mt_proxy_type="mtproxy",
        mt_proxy_host="proxy.example.com",
        mt_proxy_port=443,
        mt_proxy_secret="dd0123456789abcdef",
    )
    proxy, connection = build_proxy(settings)
    assert connection is ConnectionTcpMTProxyRandomizedIntermediate
    assert proxy == ("proxy.example.com", 443, "dd0123456789abcdef")
