from __future__ import annotations

import errno
import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from animebot.models import DownloadPlan

logger = logging.getLogger(__name__)

VIDEO_SUFFIXES = {".mkv", ".mp4", ".avi", ".mov", ".webm", ".ts", ".m2ts", ".flv", ".wmv"}

YEAR_RE = re.compile(r"[\(\[]((?:19|20)\d{2})[\)\]]")
BRACKETS_RE = re.compile(r"\[[^\]]*\]|【[^】]*】|\([^)]*\)|★[^★]*★")
CJK_RE = re.compile(r"[\u3400-\u9fff]")
GROUP_RE = re.compile(r"字幕|压制|汉化|搬运|发布|工作室|字幕组|组$|屋$|社$")
NUMBER_ONLY_RE = re.compile(r"[\d\s.]+")
SEASON_EPISODE_RE = re.compile(r"[Ss](\d{1,2})[ ._-]*[Ee](\d{1,4})")
CHINESE_EPISODE_RE = re.compile(r"第\s*(\d{1,4})\s*[集话話]")
EPISODE_RE = re.compile(r"(?:\bEP?|\bE)\s*(\d{1,4})\b", re.IGNORECASE)
DASH_EPISODE_RE = re.compile(r"\s-\s*(\d{1,4})(?:v\d)?(?:\s|$)")
BRACKET_EPISODE_RE = re.compile(r"\[(\d{1,4})(?:v\d)?\]")

JUNK_WORDS = (
    r"1080p|720p|2160p|480p|4k|8k|x264|x265|h\.?264|h\.?265|hevc|avc|aac|flac|"
    r"ddp?|web[- ]?dl|webrip|bluray|bdrip|hdtv|remux|10bit|8bit|hi10p|"
    r"简繁|简体|繁体|中字|内嵌|外挂|字幕|合集|无修|baha|cr|b-global|"
    r"\d{1,2}月新番|新番|完结|招募|raw|v2"
)
JUNK_RE = re.compile(rf"\b(?:{JUNK_WORDS})\b|(?:{JUNK_WORDS})", re.IGNORECASE)
SERIES_TAIL_RE = re.compile(r"\s*[-–—]\s*\d{1,4}\s*$")
DOTS_RE = re.compile(r"[._]+")
SPACES_RE = re.compile(r"\s+")
INVALID_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class OrganizeError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class MediaName:
    title: str
    year: int | None
    season: int | None
    episode: int | None


@dataclass(frozen=True, slots=True)
class OrganizeResult:
    destination: Path
    hardlinked: bool
    cross_device: bool
    unidentified: bool
    episode: int | None


def _stem(name: str) -> str:
    path = Path(name)
    if path.suffix.lower() in VIDEO_SUFFIXES:
        return path.stem
    return path.name


def _strip_brackets(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        inner = match.group(0).strip("[]【】()★ ").strip()
        if not inner or NUMBER_ONLY_RE.fullmatch(inner):
            return " "
        if JUNK_RE.search(inner) or GROUP_RE.search(inner):
            return " "
        if CJK_RE.search(inner):
            return f" {inner} "
        return " "

    return BRACKETS_RE.sub(replace, text)


def clean_title(name: str) -> str:
    text = _stem(name)
    text = _strip_brackets(text)
    text = SEASON_EPISODE_RE.sub(" ", text)
    text = CHINESE_EPISODE_RE.sub(" ", text)
    text = EPISODE_RE.sub(" ", text)
    text = DASH_EPISODE_RE.sub(" ", text)
    text = SERIES_TAIL_RE.sub("", text)
    text = DOTS_RE.sub(" ", text)
    text = JUNK_RE.sub(" ", text)
    text = re.sub(r"[~～]+", " ", text)
    return SPACES_RE.sub(" ", text).strip(" -–—:：,，.。")


def parse_media_name(name: str) -> MediaName:
    text = _stem(name)
    year_match = YEAR_RE.search(text)
    year = int(year_match.group(1)) if year_match else None

    season: int | None = None
    episode: int | None = None

    match = SEASON_EPISODE_RE.search(text)
    if match:
        season, episode = int(match.group(1)), int(match.group(2))
    else:
        match = CHINESE_EPISODE_RE.search(text)
        if match:
            episode = int(match.group(1))
        else:
            match = DASH_EPISODE_RE.search(text)
            if match:
                episode = int(match.group(1))
            else:
                match = BRACKET_EPISODE_RE.search(text)
                if match:
                    episode = int(match.group(1))
                else:
                    match = EPISODE_RE.search(text)
                    if match:
                        episode = int(match.group(1))

    return MediaName(title=clean_title(text), year=year, season=season, episode=episode)


def safe_name(name: str, max_length: int = 80) -> str:
    cleaned = INVALID_FILENAME_RE.sub(" ", name)
    cleaned = SPACES_RE.sub(" ", cleaned).strip(" .")
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .")
    return cleaned or "未命名"


class Organizer:
    def __init__(self, media_root: Path, unidentified_dir: Path) -> None:
        self.media_root = media_root
        self.unidentified_dir = unidentified_dir

    def organize(
        self,
        src: Path,
        plan: DownloadPlan | None = None,
        *,
        title: str | None = None,
        year: int | None = None,
        season: int | None = None,
        episode: int | None = None,
    ) -> OrganizeResult:
        if not src.exists():
            raise OrganizeError(f"源文件不存在：{src}")
        if src.suffix.lower() not in VIDEO_SUFFIXES:
            raise OrganizeError(f"不是视频文件：{src.name}")

        inferred = parse_media_name(src.name)
        series_title = title or (plan.title if plan and plan.title else None) or inferred.title
        series_title = clean_title(series_title)
        plan_year = plan.year if plan else None
        plan_season = plan.season if plan else None
        plan_episode = plan.episode if plan else None
        series_year = year if year is not None else plan_year or inferred.year
        series_season = season if season is not None else plan_season or inferred.season
        series_episode = episode if episode is not None else plan_episode or inferred.episode

        if not series_title or series_episode is None:
            return self._unidentified(src)

        season_number = series_season or 1
        folder = safe_name(f"{series_title} ({series_year})" if series_year else series_title)
        season_dir = self.media_root / folder / f"Season {season_number:02d}"
        filename = safe_name(
            f"{series_title} S{season_number:02d}E{series_episode:02d}{src.suffix.lower()}"
        )
        return self._place(src, season_dir / filename)

    def organize_unidentified(self, src: Path) -> OrganizeResult:
        return self._unidentified(src)

    def _unidentified(self, src: Path) -> OrganizeResult:
        result = self._place(src, self.unidentified_dir / safe_name(src.name))
        logger.warning("unidentified media moved to %s", result.destination)
        return OrganizeResult(
            destination=result.destination,
            hardlinked=result.hardlinked,
            cross_device=result.cross_device,
            unidentified=True,
            episode=result.episode,
        )

    def _place(self, src: Path, destination: Path) -> OrganizeResult:
        if destination.exists() and destination.stat().st_size == src.stat().st_size:
            return OrganizeResult(
                destination=destination,
                hardlinked=True,
                cross_device=False,
                unidentified=False,
                episode=parse_media_name(destination.name).episode,
            )
        destination = _dedupe(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        cross_device = False
        hardlinked = True
        try:
            os.link(src, destination)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise OrganizeError(f"创建硬链接失败：{exc}") from exc
            cross_device = True
            hardlinked = False
            shutil.copy2(src, destination)
        logger.info("organized %s -> %s", src, destination)
        return OrganizeResult(
            destination=destination,
            hardlinked=hardlinked,
            cross_device=cross_device,
            unidentified=False,
            episode=parse_media_name(destination.name).episode,
        )


def collect_videos(root: Path) -> list[Path]:
    if root.is_file():
        return [root] if root.suffix.lower() in VIDEO_SUFFIXES else []
    return sorted(
        path for path in root.rglob("*") if path.is_file() and path.suffix.lower() in VIDEO_SUFFIXES
    )


def _dedupe(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for index in range(2, 1000):
        candidate = path.with_name(f"{stem} ({index}){suffix}")
        if not candidate.exists():
            return candidate
    raise OrganizeError(f"目标文件重名过多：{path}")
