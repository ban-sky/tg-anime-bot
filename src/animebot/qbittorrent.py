from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

import aiohttp
from aiohttp import CookieJar

logger = logging.getLogger(__name__)

COMPLETE_STATES = {"uploading", "stalledUP", "queuedUP", "pausedUP", "moving"}
ERROR_STATES = {"error", "missingFiles"}


class QbitError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class TorrentStatus:
    hash: str
    name: str
    state: str
    progress: float
    size: int
    downloaded: int
    dlspeed: int
    eta: int
    content_path: str
    save_path: str

    @property
    def is_complete(self) -> bool:
        return self.progress >= 0.999 or self.state in COMPLETE_STATES

    @property
    def is_error(self) -> bool:
        return self.state in ERROR_STATES


@dataclass(frozen=True, slots=True)
class TorrentFile:
    name: str
    size: int
    progress: float
    priority: int


class QbitClient:
    """Small async qBittorrent Web API client (cookie auth, 403 re-login)."""

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        save_path: str = "/downloads/anime",
        speed_limit_mbps: float = 5,
        timeout: float = 20,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._username = username
        self._password = password
        self.save_path = save_path
        self._speed_limit_mbps = speed_limit_mbps
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: aiohttp.ClientSession | None = None
        self._logged_in = False
        self._speed_limit_applied = False

    async def __aenter__(self) -> QbitClient:
        await self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def start(self) -> None:
        if self._session is None:
            # qBittorrent usually runs on an IP address; the default cookie jar
            # silently drops cookies for IP hosts.
            self._session = aiohttp.ClientSession(
                timeout=self._timeout, cookie_jar=CookieJar(unsafe=True)
            )

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None
            self._logged_in = False

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None:
            raise QbitError("QbitClient.start() 未调用")
        return self._session

    async def login(self) -> None:
        headers = {"Referer": self._base}
        async with self.session.post(
            f"{self._base}/api/v2/auth/login",
            data={"username": self._username, "password": self._password},
            headers=headers,
        ) as resp:
            body = (await resp.text()).strip()
            if resp.status != 200 or body != "Ok.":
                raise QbitError(f"qBittorrent 登录失败：HTTP {resp.status} {body[:120]}")
        self._logged_in = True

    async def _request(self, method: str, path: str, **kwargs: Any) -> str:
        if not self._logged_in:
            await self.login()
        for attempt in range(2):
            async with self.session.request(
                method, f"{self._base}{path}", headers={"Referer": self._base}, **kwargs
            ) as resp:
                if resp.status == 403 and attempt == 0:
                    self._logged_in = False
                    await self.login()
                    continue
                body = await resp.text()
                if resp.status >= 400:
                    raise QbitError(f"qBittorrent {path} HTTP {resp.status}: {body[:160]}")
                return body
        raise QbitError(f"qBittorrent {path} 重试后仍失败")

    async def _json(self, method: str, path: str, **kwargs: Any) -> Any:
        body = await self._request(method, path, **kwargs)
        if not body.strip():
            return None
        return json.loads(body)

    async def add_magnet(self, magnet: str, save_path: str | None = None) -> None:
        body = await self._request(
            "POST",
            "/api/v2/torrents/add",
            data={
                "urls": magnet,
                "savepath": save_path or self.save_path,
                "paused": "false",
            },
        )
        if body.strip() not in ("", "Ok."):
            raise QbitError(f"qBittorrent 添加种子失败：{body[:160]}")

    async def status(self, infohash: str) -> TorrentStatus | None:
        rows = await self._json("GET", f"/api/v2/torrents/info?hashes={infohash}")
        if not rows:
            return None
        row = rows[0]
        return TorrentStatus(
            hash=str(row.get("hash", infohash)),
            name=str(row.get("name", "")),
            state=str(row.get("state", "unknown")),
            progress=float(row.get("progress", 0.0)),
            size=int(row.get("size", 0)),
            downloaded=int(row.get("downloaded", 0)),
            dlspeed=int(row.get("dlspeed", 0)),
            eta=int(row.get("eta", 8640000)),
            content_path=str(row.get("content_path", "")),
            save_path=str(row.get("save_path", "")),
        )

    async def files(self, infohash: str) -> list[TorrentFile]:
        rows = await self._json("GET", f"/api/v2/torrents/files?hashes={infohash}")
        result = []
        for row in rows or []:
            result.append(
                TorrentFile(
                    name=str(row.get("name", "")),
                    size=int(row.get("size", 0)),
                    progress=float(row.get("progress", 0.0)),
                    priority=int(row.get("priority", 0)),
                )
            )
        return result

    async def delete(self, infohash: str, delete_files: bool = False) -> None:
        await self._request(
            "POST",
            "/api/v2/torrents/delete",
            data={"hashes": infohash, "deleteFiles": "true" if delete_files else "false"},
        )

    async def apply_speed_limit(self) -> None:
        if self._speed_limit_applied or self._speed_limit_mbps <= 0:
            return
        limit = int(self._speed_limit_mbps * 1024 * 1024)
        await self._request("POST", "/api/v2/transfer/setDownloadLimit", data={"limit": str(limit)})
        self._speed_limit_applied = True
        logger.info("qBittorrent download limit set to %.1f MB/s", self._speed_limit_mbps)
