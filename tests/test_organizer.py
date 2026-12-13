from __future__ import annotations

import errno
import os

import pytest

from animebot.models import DownloadPlan, TaskKind
from animebot.organizer import (
    Organizer,
    clean_title,
    collect_videos,
    parse_media_name,
    safe_name,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("[Lilith-Raws] 葬送的芙莉莲 - 01 [1080p]", "葬送的芙莉莲"),
        ("Some.Anime.S01E02.1080p.WEB-DL.x264", "Some Anime"),
        ("【喵萌奶茶屋】[葬送的芙莉莲][03][1080p][简繁日内嵌]", "葬送的芙莉莲"),
        ("Mushoku Tensei S02E05 [Baha][WEB-DL][1080p][AVC AAC]", "Mushoku Tensei"),
    ],
)
def test_clean_title(raw: str, expected: str) -> None:
    assert clean_title(raw) == expected


@pytest.mark.parametrize(
    ("name", "season", "episode"),
    [
        ("[Group] Anime - 01 [1080p].mkv", None, 1),
        ("Anime S02E07.mkv", 2, 7),
        ("Anime 第12集.mkv", None, 12),
        ("Anime EP05.mkv", None, 5),
        ("Anime [08][1080p].mkv", None, 8),
    ],
)
def test_parse_media_name(name: str, season: int | None, episode: int | None) -> None:
    parsed = parse_media_name(name)
    assert parsed.season == season
    assert parsed.episode == episode


def test_safe_name() -> None:
    assert safe_name('a/b:c*?"<>|') == "a b c"
    assert safe_name("   ") == "未命名"


def test_organize_hardlink(tmp_path) -> None:
    src = tmp_path / "downloads" / "[Group] 葬送的芙莉莲 - 01 [1080p].mkv"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"x" * 1024)
    organizer = Organizer(tmp_path / "media", tmp_path / "media" / "_未识别")

    result = organizer.organize(
        src,
        DownloadPlan(kind=TaskKind.MAGNET, title="葬送的芙莉莲", year=2023),
    )

    expected = tmp_path / "media" / "葬送的芙莉莲 (2023)" / "Season 01" / "葬送的芙莉莲 S01E01.mkv"
    assert result.destination == expected
    assert result.hardlinked is True
    assert result.cross_device is False
    assert result.unidentified is False
    assert os.stat(expected).st_ino == os.stat(src).st_ino
    assert src.exists()


def test_organize_is_idempotent(tmp_path) -> None:
    src = tmp_path / "a" / "Anime - 01.mkv"
    src.parent.mkdir()
    src.write_bytes(b"x" * 100)
    organizer = Organizer(tmp_path / "media", tmp_path / "media" / "_未识别")

    first = organizer.organize(src, title="Anime", year=2024)
    second = organizer.organize(src, title="Anime", year=2024)
    assert first.destination == second.destination


def test_organize_dedupes_different_file(tmp_path) -> None:
    first = tmp_path / "a" / "Anime - 01.mkv"
    second = tmp_path / "b" / "Anime - 01.mkv"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_bytes(b"a" * 100)
    second.write_bytes(b"b" * 200)
    organizer = Organizer(tmp_path / "media", tmp_path / "media" / "_未识别")

    first_result = organizer.organize(first, title="Anime", year=2024)
    second_result = organizer.organize(second, title="Anime", year=2024)
    assert first_result.destination.name == "Anime S01E01.mkv"
    assert second_result.destination.name == "Anime S01E01 (2).mkv"


def test_cross_device_falls_back_to_copy(tmp_path, monkeypatch) -> None:
    src = tmp_path / "downloads" / "Anime - 01.mkv"
    src.parent.mkdir()
    src.write_bytes(b"x" * 64)

    def fake_link(*args, **kwargs):
        raise OSError(errno.EXDEV, "cross-device link")

    monkeypatch.setattr("animebot.organizer.os.link", fake_link)
    organizer = Organizer(tmp_path / "media", tmp_path / "media" / "_未识别")
    result = organizer.organize(src, title="Anime", year=2024)

    assert result.hardlinked is False
    assert result.cross_device is True
    assert result.destination.read_bytes() == b"x" * 64


def test_unidentified_when_no_episode(tmp_path) -> None:
    src = tmp_path / "downloads" / "random video.mkv"
    src.parent.mkdir()
    src.write_bytes(b"x")
    organizer = Organizer(tmp_path / "media", tmp_path / "media" / "_未识别")

    result = organizer.organize(src)
    assert result.unidentified is True
    assert result.destination == tmp_path / "media" / "_未识别" / "random video.mkv"


def test_collect_videos(tmp_path) -> None:
    (tmp_path / "a.mkv").write_bytes(b"1")
    (tmp_path / "b.txt").write_text("no")
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "c.mp4").write_bytes(b"2")
    names = [path.name for path in collect_videos(tmp_path)]
    assert names == ["a.mkv", "c.mp4"]
