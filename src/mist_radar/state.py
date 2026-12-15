"""Single-file atomic state store (data/state.json) with fine-grained stage transitions."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

from mist_radar.models import (
    TERMINAL_STAGES,
    Article,
    ScreenResult,
    StageStatus,
    StateEntry,
    StateStoreData,
)


class StateStore:
    """Manages persistent per-article processing state with atomic JSON writes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._data = self._load()

    def _load(self) -> StateStoreData:
        if not self.path.exists():
            return StateStoreData()
        raw = self.path.read_text(encoding="utf-8").strip()
        if not raw:
            return StateStoreData()
        return StateStoreData.model_validate_json(raw)

    def save(self) -> None:
        """Atomically persist state via temp-file + fsync + os.replace."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_name(f".{self.path.name}.tmp.{os.getpid()}")
        payload = self._data.model_dump_json(indent=2)
        with tmp_path.open("w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, self.path)

    @property
    def data(self) -> StateStoreData:
        return self._data

    def get(self, article_id: str) -> StateEntry | None:
        return self._data.entries.get(article_id)

    def is_terminal(self, article_id: str) -> bool:
        entry = self._data.entries.get(article_id)
        return entry is not None and entry.stage in TERMINAL_STAGES

    def upsert_fetched(self, article: Article) -> StateEntry:
        existing = self._data.entries.get(article.article_id)
        if existing is not None:
            return existing
        entry = StateEntry(
            article_id=article.article_id,
            canonical_url=article.canonical_url,
            title=article.title,
            source_name=article.source_name,
            author=article.author,
            published_at=article.published_at.isoformat() if article.published_at else None,
            stage=StageStatus.FETCHED,
            updated_at=datetime.now(UTC).isoformat(),
        )
        self._data.entries[article.article_id] = entry
        self.save()
        return entry

    def transition(
        self,
        article_id: str,
        stage: StageStatus,
        *,
        screen_result: ScreenResult | None = None,
        pdf_path: str | None = None,
        storage_ref: str | None = None,
        error: str | None = None,
    ) -> StateEntry:
        entry = self._data.entries[article_id]
        entry.stage = stage
        if screen_result is not None:
            entry.screen_result = screen_result
        if pdf_path is not None:
            entry.pdf_path = pdf_path
        if storage_ref is not None:
            entry.storage_ref = storage_ref
        entry.error = error
        entry.updated_at = datetime.now(UTC).isoformat()
        self.save()
        return entry

    def entries_in_stages(self, stages: set[StageStatus]) -> list[StateEntry]:
        return [e for e in self._data.entries.values() if e.stage in stages]

    def record_run_outcome(self, *, fetched_new_count: int) -> int:
        """Update last_run_at and consecutive_empty_runs counter; returns updated count."""
        self._data.last_run_at = datetime.now(UTC).isoformat()
        if fetched_new_count == 0:
            self._data.consecutive_empty_runs += 1
        else:
            self._data.consecutive_empty_runs = 0
        self.save()
        return self._data.consecutive_empty_runs
