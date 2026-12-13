from __future__ import annotations

from pathlib import Path

import pytest

from animebot.telegram import (
    DownloadCancelled,
    TelegramAuthError,
    TelegramDownloader,
    TelegramFile,
    safe_download_name,
    size_mb,
)


class FakeGuard:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    async def record(self, event: str, reason: str = "") -> bool:
        self.events.append((event, reason))
        return False

    async def enter_cooldown(self, hours: float, reason: str) -> None:
        self.events.append(("cooldown", reason))


class FakeClient:
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks
        self.offsets: list[int] = []

    def iter_download(self, media, offset: int = 0, request_size: int = 0):
        self.offsets.append(offset)

        async def generator():
            for chunk in self.chunks:
                yield chunk

        return generator()


def make_downloader(guard: FakeGuard | None = None) -> TelegramDownloader:
    return TelegramDownloader(guard or FakeGuard(), speed_limit_mbps=10, sleep=_noop)  # type: ignore[arg-type]


async def _noop(_seconds: float) -> None:
    return None


def file(size: int = 4) -> TelegramFile:
    return TelegramFile(name="Show S01E01.mkv", size=size, media=object())


async def test_download_writes_and_reports(tmp_path: Path) -> None:
    client = FakeClient([b"ab", b"cd"])
    progress: list[tuple[int, int]] = []

    async def on_progress(done: int, total: int) -> None:
        progress.append((done, total))

    result = await make_downloader().download(
        client,
        file(),
        tmp_path / "out.mkv",
        task_id="t1",
        on_progress=on_progress,
    )

    assert result == tmp_path / "out.mkv"
    assert result.read_bytes() == b"abcd"
    assert progress == [(2, 4), (4, 4)]
    assert not (tmp_path / "out.mkv.part").exists()


async def test_download_resumes_part_file(tmp_path: Path) -> None:
    (tmp_path / "out.mkv.part").write_bytes(b"ab")
    client = FakeClient([b"cd"])

    result = await make_downloader().download(client, file(), tmp_path / "out.mkv", task_id="t1")

    assert client.offsets == [2]
    assert result.read_bytes() == b"abcd"


async def test_download_cancel_keeps_part(tmp_path: Path) -> None:
    client = FakeClient([b"ab", b"cd"])

    async def cancelled() -> bool:
        return True

    with pytest.raises(DownloadCancelled):
        await make_downloader().download(
            client,
            file(),
            tmp_path / "out.mkv",
            task_id="t1",
            is_cancelled=cancelled,
        )
    assert (tmp_path / "out.mkv.part").exists()


def test_safe_download_name() -> None:
    assert safe_download_name("a/b\\c.mkv", "x") == "a b c.mkv"
    assert safe_download_name("", "fallback") == "fallback"
    assert safe_download_name("../../etc/passwd", "x").startswith(".")


def test_size_mb_rounds_up() -> None:
    assert size_mb(0) == 0
    assert size_mb(1) == 1
    assert size_mb(1024**2) == 1
    assert size_mb(1024**2 + 1) == 2


class BadClient:
    async def get_messages(self, channel: str, ids: int):
        raise RuntimeError("AuthKeyUnregisteredError: session revoked")


async def test_auth_error_becomes_telegram_auth_error() -> None:
    guard = FakeGuard()
    downloader = make_downloader(guard)
    with pytest.raises(TelegramAuthError):
        await downloader.resolve(BadClient(), "chan", 1)
    assert guard.events[0][0] == "auth_error"
