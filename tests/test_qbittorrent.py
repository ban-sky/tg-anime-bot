from __future__ import annotations

import aiohttp.web as web
import pytest
import pytest_asyncio
from aiohttp.test_utils import TestServer

from animebot.qbittorrent import QbitClient, QbitError


@pytest_asyncio.fixture
async def qbit():
    state = {
        "logins": 0,
        "adds": [],
        "deletes": [],
        "speed_limit": None,
        "status": [],
        "files": [],
        "force_403": False,
    }

    async def login(request: web.Request) -> web.Response:
        form = await request.post()
        if form.get("username") != "admin" or form.get("password") != "secret":
            return web.Response(text="Fails.")
        state["logins"] += 1
        response = web.Response(text="Ok.")
        response.set_cookie("SID", "test-cookie")
        return response

    def authorized(request: web.Request) -> bool:
        return request.cookies.get("SID") == "test-cookie"

    async def info(request: web.Request) -> web.Response:
        if not authorized(request):
            return web.Response(status=403)
        if state["force_403"]:
            state["force_403"] = False
            return web.Response(status=403)
        return web.json_response(state["status"])

    async def files(request: web.Request) -> web.Response:
        if not authorized(request):
            return web.Response(status=403)
        return web.json_response(state["files"])

    async def add(request: web.Request) -> web.Response:
        if not authorized(request):
            return web.Response(status=403)
        form = await request.post()
        state["adds"].append(dict(form))
        return web.Response(text="Ok.")

    async def delete(request: web.Request) -> web.Response:
        if not authorized(request):
            return web.Response(status=403)
        form = await request.post()
        state["deletes"].append(dict(form))
        return web.Response(text="")

    async def set_limit(request: web.Request) -> web.Response:
        if not authorized(request):
            return web.Response(status=403)
        form = await request.post()
        state["speed_limit"] = int(form["limit"])
        return web.Response(text="")

    app = web.Application()
    app.router.add_post("/api/v2/auth/login", login)
    app.router.add_get("/api/v2/torrents/info", info)
    app.router.add_get("/api/v2/torrents/files", files)
    app.router.add_post("/api/v2/torrents/add", add)
    app.router.add_post("/api/v2/torrents/delete", delete)
    app.router.add_post("/api/v2/transfer/setDownloadLimit", set_limit)
    server = TestServer(app)
    await server.start_server()
    yield str(server.make_url("/")).rstrip("/"), state
    await server.close()


def make_client(base_url: str, password: str = "secret") -> QbitClient:
    return QbitClient(base_url, "admin", password, save_path="/downloads/anime")


async def test_login_add_status_files_delete(qbit) -> None:
    base_url, state = qbit
    state["status"] = [
        {
            "hash": "abc123",
            "name": "Some Anime",
            "state": "downloading",
            "progress": 0.5,
            "size": 1000,
            "downloaded": 500,
            "dlspeed": 100,
            "eta": 5,
            "content_path": "/downloads/anime/Some Anime",
            "save_path": "/downloads/anime",
        }
    ]
    state["files"] = [{"name": "Some Anime/01.mkv", "size": 1000, "progress": 0.5, "priority": 1}]

    client = make_client(base_url)
    await client.start()
    try:
        await client.add_magnet("magnet:?xt=urn:btih:abc", save_path="/downloads/anime")
        assert state["adds"][0]["urls"] == "magnet:?xt=urn:btih:abc"
        assert state["adds"][0]["savepath"] == "/downloads/anime"

        status = await client.status("abc123")
        assert status is not None
        assert status.progress == 0.5
        assert status.is_complete is False

        files = await client.files("abc123")
        assert files[0].name == "Some Anime/01.mkv"

        await client.delete("abc123")
        assert state["deletes"][0]["deleteFiles"] == "false"

        await client.apply_speed_limit()
        assert state["speed_limit"] == 5 * 1024 * 1024
    finally:
        await client.close()


async def test_relogin_on_403(qbit) -> None:
    base_url, state = qbit
    state["force_403"] = True
    client = make_client(base_url)
    await client.start()
    try:
        assert await client.status("abc123") is None
        assert state["logins"] == 2
    finally:
        await client.close()


async def test_bad_password_raises(qbit) -> None:
    base_url, _ = qbit
    client = make_client(base_url, password="wrong")
    await client.start()
    try:
        with pytest.raises(QbitError, match="登录失败"):
            await client.add_magnet("magnet:?xt=urn:btih:abc")
    finally:
        await client.close()


async def test_complete_state(qbit) -> None:
    base_url, state = qbit
    state["status"] = [
        {
            "hash": "abc123",
            "name": "Some Anime",
            "state": "uploading",
            "progress": 1.0,
            "size": 1000,
            "downloaded": 1000,
            "dlspeed": 0,
            "eta": 0,
            "content_path": "/downloads/anime/Some Anime",
            "save_path": "/downloads/anime",
        }
    ]
    client = make_client(base_url)
    await client.start()
    try:
        status = await client.status("abc123")
        assert status is not None
        assert status.is_complete
    finally:
        await client.close()
