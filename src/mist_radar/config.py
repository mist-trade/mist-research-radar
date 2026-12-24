"""Pydantic configuration loading and validation for mist-research-radar."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from mist_radar.models import SourceType


class FeedConfig(BaseModel):
    name: str
    type: SourceType = SourceType.WECHAT
    url: str
    enabled: bool = True
    tags: list[str] = Field(default_factory=list)


class FeedsFileConfig(BaseModel):
    feeds: list[FeedConfig] = Field(default_factory=list)


class ModelEntry(BaseModel):
    id: str
    vendor: str = "unknown"
    note: str = ""

    @field_validator("id")
    @classmethod
    def _reject_meta_models(cls, value: str) -> str:
        lower = value.strip().lower()
        if (
            lower.startswith("meta/")
            or lower.startswith("meta-llama/")
            or ("/llama" in lower and "meta" in lower)
        ):
            raise ValueError(f"Meta models are disallowed in the fallback chain: {value}")
        return value.strip()


class ModelsFileConfig(BaseModel):
    timeout_seconds: float = Field(default=45.0, gt=0)
    temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    max_tokens: int = Field(default=900, gt=0)
    reasoning_effort: str | None = "low"
    models: list[ModelEntry] = Field(default_factory=list)


class PrefilterRulesConfig(BaseModel):
    min_char_count: int = Field(default=600, ge=0)
    max_screening_input_chars: int = Field(default=12000, gt=0)
    title_blacklist_regex: list[str] = Field(default_factory=list)
    content_blacklist_regex: list[str] = Field(default_factory=list)


class SentinelConfig(BaseModel):
    consecutive_empty_runs_threshold: int = Field(default=3, ge=1)
    alert_on_feed_errors: bool = True
    alert_on_all_models_failed: bool = True


class ScreeningRulesConfig(BaseModel):
    min_pass_score: int = Field(default=65, ge=0, le=100)


class RulesFileConfig(BaseModel):
    start_date: date = date(2026, 1, 1)
    lookback_days: int = Field(default=3, ge=0)
    prefilter: PrefilterRulesConfig = Field(default_factory=PrefilterRulesConfig)
    sentinel: SentinelConfig = Field(default_factory=SentinelConfig)
    screening: ScreeningRulesConfig = Field(default_factory=ScreeningRulesConfig)

    def effective_since(self, now: datetime | None = None) -> datetime:
        """Compute effective ingestion cutoff: max(start_date, now - lookback_days)."""
        ref = now or datetime.now(UTC)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=UTC)
        start_dt = datetime(
            self.start_date.year,
            self.start_date.month,
            self.start_date.day,
            tzinfo=UTC,
        )
        lookback_dt = ref - timedelta(days=self.lookback_days)
        return max(start_dt, lookback_dt)


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_http_referer: str = "https://local.mist-research-radar"
    openrouter_app_title: str = "mist-research-radar"

    we_mp_rss_base_url: str = "http://we-mp-rss:8001"
    feishu_webhook_url: str = ""

    storage_backend: Literal["local", "gdrive"] = "local"
    local_output_dir: Path = Path("data/output")

    gdrive_credentials_file: Path = Path("credentials.json")
    gdrive_token_file: Path = Path("token.json")
    gdrive_root_folder: str = "Quant_Inbox"

    playwright_channel: str = ""

    config_dir: Path = Path("config")
    prompts_dir: Path = Path("prompts")
    data_dir: Path = Path("data")
    tz: str = "Asia/Shanghai"


class RuntimeConfig(BaseModel):
    settings: AppSettings
    feeds: list[FeedConfig]
    models: ModelsFileConfig
    rules: RulesFileConfig
    tombstones_text: str
    screening_prompt: str


def _load_yaml_file(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"Expected YAML mapping in {path}, got {type(raw).__name__}")
    return raw


def _resolve_with_example(config_dir: Path, primary: str, fallback: str) -> Path:
    primary_path = config_dir / primary
    if primary_path.exists():
        return primary_path
    fallback_path = config_dir / fallback
    if fallback_path.exists():
        return fallback_path
    return primary_path


def load_runtime_config(
    *,
    env_file: Path | None = None,
    config_dir: Path | None = None,
    prompts_dir: Path | None = None,
    data_dir: Path | None = None,
) -> RuntimeConfig:
    """Load and validate environment settings, YAML configs, tombstones, and prompts."""
    settings = (
        AppSettings(_env_file=str(env_file))  # type: ignore[call-arg]
        if env_file is not None
        else AppSettings()
    )

    if config_dir is not None:
        settings.config_dir = config_dir
    if prompts_dir is not None:
        settings.prompts_dir = prompts_dir
    if data_dir is not None:
        settings.data_dir = data_dir

    feeds_path = _resolve_with_example(settings.config_dir, "feeds.yaml", "feeds.example.yaml")
    models_path = _resolve_with_example(settings.config_dir, "models.yaml", "models.example.yaml")
    rules_path = settings.config_dir / "rules.yaml"
    tombstones_path = settings.config_dir / "tombstones.md"
    screening_prompt_path = settings.prompts_dir / "screening_prompt.md"

    feeds_cfg = FeedsFileConfig.model_validate(_load_yaml_file(feeds_path))
    models_cfg = ModelsFileConfig.model_validate(_load_yaml_file(models_path))
    rules_cfg = RulesFileConfig.model_validate(_load_yaml_file(rules_path))

    tombstones_text = (
        tombstones_path.read_text(encoding="utf-8").strip() if tombstones_path.exists() else ""
    )
    screening_prompt = (
        screening_prompt_path.read_text(encoding="utf-8").strip()
        if screening_prompt_path.exists()
        else ""
    )

    return RuntimeConfig(
        settings=settings,
        feeds=feeds_cfg.feeds,
        models=models_cfg,
        rules=rules_cfg,
        tombstones_text=tombstones_text,
        screening_prompt=screening_prompt,
    )
