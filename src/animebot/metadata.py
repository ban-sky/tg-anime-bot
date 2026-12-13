from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Metadata:
    title: str
    year: int | None = None
    season: int | None = None
    episode: int | None = None
    source: str = ""


def _year(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(str(value)[:4])
    except (TypeError, ValueError):
        return None


def parse_bangumi(payload: dict[str, Any]) -> Metadata | None:
    data = payload.get("data") or []
    if not data:
        return None
    item = data[0]
    title = (item.get("name_cn") or item.get("name") or "").strip()
    if not title:
        return None
    return Metadata(
        title=title,
        year=_year(item.get("date") or item.get("air_date")),
        source="bangumi",
    )


def parse_tmdb(payload: dict[str, Any]) -> Metadata | None:
    results = payload.get("results") or []
    if not results:
        return None
    item = results[0]
    title = (item.get("name") or item.get("original_name") or "").strip()
    if not title:
        return None
    return Metadata(title=title, year=_year(item.get("first_air_date")), source="tmdb")


class BangumiClient:
    def __init__(
        self,
        *,
        base_url: str = "https://api.bgm.tv",
        user_agent: str = "tg-anime-bot/0.1",
        timeout: float = 10,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._user_agent = user_agent
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def search(self, title: str) -> Metadata | None:
        payload = await self._post(
            "/v0/search/subjects?limit=5",
            {"keyword": title, "filter": {"type": [2]}},
        )
        return parse_bangumi(payload)

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        headers = {"User-Agent": self._user_agent, "Content-Type": "application/json"}
        async with aiohttp.ClientSession(timeout=self._timeout) as session:
            async with session.post(f"{self._base}{path}", json=body, headers=headers) as resp:
                resp.raise_for_status()
                return await resp.json()


class TmdbClient:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.themoviedb.org/3",
        timeout: float = 10,
    ) -> None:
        self._api_key = api_key
        self._base = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def search(self, title: str) -> Metadata | None:
        params = {"api_key": self._api_key, "query": title, "language": "zh-CN"}
        async with aiohttp.ClientSession(timeout=self._timeout) as session:
            async with session.get(f"{self._base}/search/tv", params=params) as resp:
                resp.raise_for_status()
                return parse_tmdb(await resp.json())


class MetadataResolver:
    """Bangumi first, TMDB as an optional fallback; never blocks a download."""

    def __init__(
        self,
        bangumi: BangumiClient | None = None,
        tmdb: TmdbClient | None = None,
    ) -> None:
        self._bangumi = bangumi
        self._tmdb = tmdb

    async def resolve(self, title: str) -> Metadata | None:
        title = title.strip()
        if not title:
            return None
        if self._bangumi is not None:
            try:
                metadata = await self._bangumi.search(title)
                if metadata is not None:
                    return metadata
            except Exception as exc:  # noqa: BLE001 - metadata is best effort
                logger.info("Bangumi lookup failed for %r: %s", title, exc)
        if self._tmdb is not None:
            try:
                return await self._tmdb.search(title)
            except Exception as exc:  # noqa: BLE001
                logger.info("TMDB lookup failed for %r: %s", title, exc)
        return None
