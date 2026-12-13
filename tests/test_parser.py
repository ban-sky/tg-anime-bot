from __future__ import annotations

import pytest

from animebot.parser import (
    NotPublicChannel,
    ParseError,
    UnsupportedSource,
    magnet_dedupe_key,
    parse_channel_ref,
    parse_direct_link,
    parse_magnet,
    telegram_dedupe_key,
)


@pytest.mark.parametrize(
    "text",
    [
        "https://t.me/anime_channel/12345",
        "t.me/anime_channel/12345",
        "https://t.me/s/anime_channel/12345",
        "@anime_channel/12345",
        "https://t.me/anime_channel/12345?single",
    ],
)
def test_parse_public_channel(text: str) -> None:
    ref = parse_channel_ref(text)
    assert ref.channel == "anime_channel"
    assert ref.message_id == 12345


def test_parse_private_channel_rejected() -> None:
    with pytest.raises(NotPublicChannel):
        parse_channel_ref("https://t.me/c/123456789/42")


def test_parse_invite_rejected() -> None:
    with pytest.raises(NotPublicChannel):
        parse_channel_ref("https://t.me/+abcdefghij")


def test_parse_channel_without_message_id() -> None:
    with pytest.raises(ParseError):
        parse_channel_ref("https://t.me/anime_channel")


def test_parse_episode_suffix() -> None:
    ref = parse_channel_ref("https://t.me/anime_channel/99/S02E07")
    assert ref.season == 2
    assert ref.episode == 7


def test_parse_hex_magnet() -> None:
    magnet = "magnet:?xt=urn:btih:" + "A" * 40 + "&dn=Some%20Anime"
    info = parse_magnet(magnet)
    assert info.infohash == "a" * 40
    assert info.magnet == magnet
    assert info.display_name == "Some Anime"


def test_parse_base32_magnet() -> None:
    magnet = "magnet:?xt=urn:btih:ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    info = parse_magnet(magnet)
    assert len(info.infohash) == 40


def test_parse_invalid_magnet() -> None:
    with pytest.raises(UnsupportedSource):
        parse_magnet("https://example.com/file.mkv")
    with pytest.raises(ParseError):
        parse_magnet("magnet:?xt=urn:btih:not-a-valid-hash")


def test_parse_direct_link() -> None:
    assert parse_direct_link("https://cdn.example.com/a/b.mkv?token=1") == (
        "https://cdn.example.com/a/b.mkv?token=1"
    )
    with pytest.raises(UnsupportedSource):
        parse_direct_link("ftp://example.com/a.mkv")


def test_dedupe_keys() -> None:
    assert magnet_dedupe_key("ABC") == "magnet:abc"
    assert telegram_dedupe_key("ch", 1, "unique") == "tg:unique"
