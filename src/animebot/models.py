from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class TaskState(StrEnum):
    QUEUED = "QUEUED"
    FETCHING = "FETCHING"
    DOWNLOADING = "DOWNLOADING"
    ORGANIZING = "ORGANIZING"
    DONE = "DONE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class TaskKind(StrEnum):
    MAGNET = "magnet"
    HTTP = "http"
    TELEGRAM_FILE = "telegram_file"


class Phase(StrEnum):
    QUIET = "quiet"
    TRIAL = "trial"
    NORMAL = "normal"


ACTIVE_STATES = (
    TaskState.QUEUED,
    TaskState.FETCHING,
    TaskState.DOWNLOADING,
    TaskState.ORGANIZING,
)


@dataclass(slots=True)
class DownloadPlan:
    kind: TaskKind
    source_url: str = ""
    title: str | None = None
    magnet: str | None = None
    infohash: str | None = None
    http_url: str | None = None
    channel: str | None = None
    message_id: int | None = None
    file_id: int | None = None
    file_unique_id: str | None = None
    file_name: str | None = None
    file_size: int | None = None
    season: int | None = None
    episode: int | None = None
    year: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        payload = asdict(self)
        payload["kind"] = self.kind.value
        return json.dumps(payload, ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | None) -> DownloadPlan | None:
        if not raw:
            return None
        payload = json.loads(raw)
        payload["kind"] = TaskKind(payload["kind"])
        return cls(**payload)


@dataclass(slots=True)
class Task:
    id: str
    dedupe_key: str
    source_url: str
    kind: TaskKind
    state: TaskState
    chat_id: int | None = None
    status_message_id: int | None = None
    plan: DownloadPlan | None = None
    progress: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    resume_offset: int = 0
    attempts: int = 0
    error: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @property
    def is_active(self) -> bool:
        return self.state in ACTIVE_STATES


@dataclass(frozen=True, slots=True)
class GuardHealth:
    enabled: bool
    phase: Phase
    day_index: int
    reads_today: int
    downloads_today: int
    bytes_today: int
    consecutive_failures: int
    cooldown_until: datetime | None
    cooldown_reason: str | None
