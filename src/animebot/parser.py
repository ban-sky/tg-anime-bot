from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

MAGNET_RE = re.compile(r"magnet:\?xt=urn:btih:([A-Za-z0-9]+)[^\s<>\"']*", re.IGNORECASE)
HEX_RE = re.compile(r"^[0-9a-fA-F]{40}$")
BASE32_RE = re.compile(r"^[A-Za-z2-7]{32}$")
CHANNEL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
MESSAGE_RE = re.compile(r"^\d{1,8}$")
EPISODE_PATTERNS = (
    re.compile(r"[Ee][Pp]?(\d{1,4})$"),
    re.compile(r"第(\d{1,4})[话話集]"),
)


class ParseError(ValueError):
    """User-facing parse failure."""


class NotPublicChannel(ParseError):
    pass


class UnsupportedSource(ParseError):
    pass


@dataclass(frozen=True, slots=True)
class ChannelRef:
    channel: str
    message_id: int
    season: int | None = None
    episode: int | None = None


@dataclass(frozen=True, slots=True)
class MagnetInfo:
    magnet: str
    infohash: str
    display_name: str | None = None


def parse_channel_ref(text: str) -> ChannelRef:
    """Parse a public channel post link, e.g. t.me/foo/123 or https://t.me/foo/123."""
    raw = text.strip()
    if not raw:
        raise ParseError("链接为空。")

    if raw.startswith(("http://", "https://")):
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
        if host in ("t.me", "www.t.me", "telegram.me", "www.telegram.me"):
            segments = [segment for segment in parts.path.split("/") if segment]
        else:
            raise UnsupportedSource("只支持 t.me 公开频道链接。")
    else:
        body = raw.split("?", 1)[0].split("#", 1)[0]
        for prefix in ("t.me/", "www.t.me/", "telegram.me/", "https://t.me/", "http://t.me/"):
            if body.lower().startswith(prefix):
                body = body[len(prefix) :]
                break
        body = body.lstrip("@")
        segments = [segment for segment in body.split("/") if segment]
        if len(segments) == 1 and ":" in segments[0]:
            segments = [segment for segment in segments[0].split(":") if segment]

    if not segments:
        raise ParseError("无法识别频道链接。")
    if segments[0] == "s":
        segments = segments[1:]
    if not segments:
        raise ParseError("无法识别频道链接。")
    if segments[0] == "c":
        raise NotPublicChannel("这是私有频道链接（t.me/c/...），不加群无法读取。")
    if segments[0].startswith("+") or segments[0].lower() == "joinchat":
        raise NotPublicChannel("这是群组邀请链接，不是公开频道帖子。")
    if len(segments) < 2 or not MESSAGE_RE.match(segments[1]):
        raise ParseError("链接格式应为 t.me/<频道>/<消息ID>。")

    channel = segments[0]
    if not CHANNEL_RE.match(channel):
        raise ParseError(f"频道用户名不合法：{channel}")
    message_id = int(segments[1])
    if message_id <= 0:
        raise ParseError("消息 ID 必须大于 0。")

    remainder = segments[2] if len(segments) > 2 else ""
    season, episode = _extract_episode(remainder)
    return ChannelRef(channel=channel, message_id=message_id, season=season, episode=episode)


def parse_magnet(text: str) -> MagnetInfo:
    match = MAGNET_RE.search(text)
    if not match:
        raise UnsupportedSource("不是磁力链接。")
    infohash = _normalize_infohash(match.group(1))
    magnet = match.group(0)
    query = parse_qs(urlsplit(magnet).query)
    names = query.get("dn")
    display_name = names[0] if names else None
    return MagnetInfo(magnet=magnet, infohash=infohash, display_name=display_name)


def parse_direct_link(text: str) -> str:
    url = text.strip().split()[0] if text.strip() else ""
    if not url:
        raise ParseError("链接为空。")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UnsupportedSource("只支持匿名 HTTP(S) 直链。")
    return url


def looks_like_magnet(text: str) -> bool:
    return bool(MAGNET_RE.search(text))


def looks_like_direct_link(text: str) -> bool:
    return text.strip().lower().startswith(("http://", "https://"))


def magnet_dedupe_key(infohash: str) -> str:
    return f"magnet:{infohash.lower()}"


def telegram_dedupe_key(channel: str, message_id: int, file_unique_id: str | None) -> str:
    if file_unique_id:
        return f"tg:{file_unique_id}"
    digest = hashlib.sha1(f"{channel}/{message_id}".encode()).hexdigest()[:16]
    return f"tg:{channel}/{message_id}:{digest}"


def _normalize_infohash(value: str) -> str:
    if HEX_RE.match(value):
        return value.lower()
    if BASE32_RE.match(value):
        raw = _decode_base32(value)
        return raw.hex()
    raise ParseError("磁力链接的 infohash 不是合法的 40 位十六进制或 32 位 Base32。")


def _decode_base32(value: str) -> bytes:
    import base64

    padded = value.upper() + "=" * ((8 - len(value) % 8) % 8)
    return base64.b32decode(padded)


def _extract_episode(segment: str) -> tuple[int | None, int | None]:
    if not segment:
        return None, None
    season: int | None = None
    season_match = re.search(r"[Ss](\d{1,2})", segment)
    if season_match:
        season = int(season_match.group(1))
    for pattern in EPISODE_PATTERNS:
        episode_match = pattern.search(segment)
        if episode_match:
            return season, int(episode_match.group(1))
    return season, None
