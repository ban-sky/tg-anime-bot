from __future__ import annotations

from animebot.redact import redact


def test_redacts_bot_tokens() -> None:
    token = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"
    assert redact(f"login failed for {token}") == "login failed for <redacted-token>"


def test_keeps_ordinary_text() -> None:
    assert redact("FloodWait 1200s") == "FloodWait 1200s"
