"""Core domain models for mist-research-radar."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator


class SourceType(StrEnum):
    WECHAT = "wechat"
    GENERIC_WEB = "generic_web"
    NATIVE_PDF = "native_pdf"


class ScreenVerdict(StrEnum):
    PASS = "PASS"
    REJECT = "REJECT"


class StageStatus(StrEnum):
    FETCHED = "fetched"
    PREFILTER_REJECTED = "prefilter_rejected"
    SCREEN_REJECTED = "screen_rejected"
    SCREEN_PASSED = "screen_passed"
    RENDERED = "rendered"
    UPLOADED = "uploaded"
    NOTIFIED = "notified"
    FAILED = "failed"


TERMINAL_STAGES: frozenset[StageStatus] = frozenset(
    {
        StageStatus.PREFILTER_REJECTED,
        StageStatus.SCREEN_REJECTED,
        StageStatus.NOTIFIED,
    }
)


class Article(BaseModel):
    article_id: str
    source_name: str
    source_type: SourceType
    title: str
    url: str
    canonical_url: str
    author: str = ""
    published_at: datetime | None = None
    raw_html: str = ""
    summary: str = ""
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class PrefilterResult(BaseModel):
    passed: bool
    reason: str
    char_count: int = 0


class ScreenResult(BaseModel):
    verdict: ScreenVerdict
    score: int = Field(ge=0, le=100)
    category: str = "未分类"
    one_line_summary: str = ""
    key_insights: list[str] = Field(default_factory=list)
    tombstone_conflict: str | None = None
    reason: str = ""
    model_used: str = ""

    @field_validator("verdict", mode="before")
    @classmethod
    def _normalize_verdict(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("tombstone_conflict", mode="before")
    @classmethod
    def _normalize_tombstone(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text or text.lower() in {"null", "none", "n/a", "无"}:
            return None
        return text


class StateEntry(BaseModel):
    article_id: str
    canonical_url: str
    title: str
    source_name: str
    author: str = ""
    published_at: str | None = None
    stage: StageStatus = StageStatus.FETCHED
    screen_result: ScreenResult | None = None
    pdf_path: str | None = None
    storage_ref: str | None = None
    error: str | None = None
    updated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class StateStoreData(BaseModel):
    version: int = 1
    last_run_at: str | None = None
    consecutive_empty_runs: int = 0
    entries: dict[str, StateEntry] = Field(default_factory=dict)


class RunStats(BaseModel):
    run_date: str
    feeds_total: int = 0
    feeds_failed: int = 0
    fetched_new: int = 0
    resumed: int = 0
    prefilter_rejected: int = 0
    screen_passed: int = 0
    screen_rejected: int = 0
    screen_failed: int = 0
    rendered: int = 0
    uploaded: int = 0
    notified: int = 0
    errors: list[str] = Field(default_factory=list)
