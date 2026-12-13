from __future__ import annotations

from pathlib import Path

import aiohttp.web as web
import pytest
import pytest_asyncio
from aiohttp.test_utils import TestServer

from animebot.http_source import HttpDownloader
from animebot.telegram import DownloadCancelled

DATA = b"0123456789"


async def _noop(_seconds: float) -> None:
    return None


@pytest_asyncio.fixture
async def range_server():
    async def handler(request: web.Request) -> web.Response:
        header = request.headers.get("Range")
        if header:
            start = int(header.removeprefix("bytes=").split("-")[0])
            return web.Response(
                body=DATA[start:],
                status=206,
                headers={"Content-Range": f"bytes {start}-{len(DATA) - 1}/{len(DATA)}"},
            )
        return web.Response(body=DATA)

    app = web.Application()
    app.router.add_get("/file.mkv", handler)
    async with TestServer(app) as server:
        yield str(server.make_url("/file.mkv"))


async def test_download_writes_file(tmp_path: Path, range_server: str) -> None:
    downloader = HttpDownloader(speed_limit_mbps=100, sleep=_noop)
    progress: list[tuple[int, int]] = []
    target = tmp_path / "out.mkv"

    async def on_progress(done: int, total: int) -> None:
        progress.append((done, total))

    await downloader.download(range_server, target, on_progress=on_progress)
    assert target.read_bytes() == DATA
    assert progress and progress[-1] == (len(DATA), len(DATA))


async def test_resume_from_part(tmp_path: Path, range_server: str) -> None:
    target = tmp_path / "out.mkv"
    part = target.with_name(target.name + ".part")
    part.write_bytes(DATA[:4])
    downloader = HttpDownloader(speed_limit_mbps=100, sleep=_noop)

    await downloader.download(range_server, target)
    assert target.read_bytes() == DATA
    assert not part.exists()


async def test_cancel_keeps_part(tmp_path: Path, range_server: str) -> None:
    downloader = HttpDownloader(speed_limit_mbps=0.1, sleep=_noop)
    target = tmp_path / "out.mkv"

    async def cancelled() -> bool:
        return True

    with pytest.raises(DownloadCancelled):
        await downloader.download(range_server, target, is_cancelled=cancelled)
    assert target.with_name(target.name + ".part").exists()
    assert not target.exists()
