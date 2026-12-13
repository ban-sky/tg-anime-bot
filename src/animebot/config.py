from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Telegram Bot API
    bot_token: SecretStr
    admin_user_id: int
    bot_proxy_url: str | None = None

    # MTProto user session
    telegram_api_id: int | None = None
    telegram_api_hash: SecretStr | None = None
    telegram_session_path: Path = Path("/session/animebot")
    account_created_at: date | None = None
    account_enabled: bool = True

    mt_proxy_type: Literal["none", "socks5", "mtproxy"] = "none"
    mt_proxy_host: str | None = None
    mt_proxy_port: int | None = None
    mt_proxy_secret: SecretStr | None = None
    mt_proxy_user: str | None = None
    mt_proxy_pass: SecretStr | None = None

    # qBittorrent
    qbit_url: str = "http://qbittorrent:8080"
    qbit_username: str = "admin"
    qbit_password: SecretStr = SecretStr("adminadmin")
    qbit_save_path: str = "/downloads/anime"

    # Paths
    data_dir: Path = Path("/data")
    download_dir: Path = Path("/downloads")
    media_dir: Path = Path("/media/动漫")
    unidentified_dirname: str = "_未识别"

    # Limits
    daily_bytes_limit_gb: float = Field(default=15, gt=0)
    speed_limit_mbps: float = Field(default=5, gt=0)
    min_request_interval_sec: int = Field(default=2, ge=0)
    max_concurrent: int = Field(default=1, ge=1)
    quota_tz: str = "UTC"

    # Metadata
    bangumi_enabled: bool = True
    bangumi_user_agent: str = "tg-anime-bot/0.1 (https://github.com/ban-sky/tg-anime-bot)"
    tmdb_api_key: SecretStr | None = None

    @field_validator(
        "bot_proxy_url",
        "telegram_api_hash",
        "mt_proxy_host",
        "mt_proxy_secret",
        "mt_proxy_user",
        "mt_proxy_pass",
        "tmdb_api_key",
        mode="before",
    )
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("telegram_api_id", "mt_proxy_port", "account_created_at", mode="before")
    @classmethod
    def _blank_to_none_scalar(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("quota_tz")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:  # pragma: no cover - config error path
            raise ValueError(f"未知时区：{value}") from exc
        return value

    @model_validator(mode="after")
    def _check_proxy(self) -> Settings:
        if self.bot_proxy_url and not self.bot_proxy_url.startswith(
            ("socks5://", "socks5h://", "http://", "https://")
        ):
            raise ValueError("BOT_PROXY_URL 只能是 socks5:// 或 http(s)://")
        if self.mt_proxy_type != "none":
            if not self.mt_proxy_host or not self.mt_proxy_port:
                raise ValueError("设置了 MT_PROXY_TYPE 时必须填 MT_PROXY_HOST 与 MT_PROXY_PORT")
            if self.mt_proxy_type == "mtproxy" and not self.mt_proxy_secret:
                raise ValueError("MT_PROXY_TYPE=mtproxy 时必须填 MT_PROXY_SECRET")
        return self

    @property
    def database_path(self) -> Path:
        return self.data_dir / "animebot.db"

    @property
    def unidentified_dir(self) -> Path:
        return self.media_dir / self.unidentified_dirname

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.download_dir,
            self.telegram_session_path.parent,
            self.media_dir,
            self.unidentified_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)
