"""Unit tests for atomic single-file StateStore."""

from __future__ import annotations

from pathlib import Path

from mist_radar.models import Article, ScreenResult, ScreenVerdict, SourceType, StageStatus
from mist_radar.state import StateStore


def _make_article(article_id: str = "art-001") -> Article:
    return Article(
        article_id=article_id,
        source_name="demo-feed",
        source_type=SourceType.WECHAT,
        title="测试量化研报",
        url="https://mp.weixin.qq.com/s/abc",
        canonical_url="https://mp.weixin.qq.com/s/abc",
        raw_html="<p>hello</p>",
    )


def test_state_atomic_persistence_and_transitions(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    store = StateStore(state_file)
    article = _make_article()

    entry = store.upsert_fetched(article)
    assert entry.stage == StageStatus.FETCHED
    assert state_file.exists()
    assert not store.is_terminal(article.article_id)

    sr = ScreenResult(
        verdict=ScreenVerdict.PASS,
        score=82,
        category="量价因子",
        one_line_summary="有样本外验证",
        key_insights=["要点A"],
        reason="逻辑扎实",
        model_used="deepseek/deepseek-chat-v3-0324:free",
    )
    store.transition(article.article_id, StageStatus.SCREEN_PASSED, screen_result=sr)
    store.transition(article.article_id, StageStatus.RENDERED, pdf_path="/tmp/a.pdf")
    store.transition(article.article_id, StageStatus.UPLOADED, storage_ref="gdrive://123")
    store.transition(article.article_id, StageStatus.NOTIFIED)

    # Reload from disk to verify atomic persistence
    reloaded = StateStore(state_file)
    loaded_entry = reloaded.get(article.article_id)
    assert loaded_entry is not None
    assert loaded_entry.stage == StageStatus.NOTIFIED
    assert loaded_entry.storage_ref == "gdrive://123"
    assert loaded_entry.screen_result is not None
    assert loaded_entry.screen_result.score == 82
    assert reloaded.is_terminal(article.article_id)


def test_consecutive_empty_runs_counter(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    assert store.record_run_outcome(fetched_new_count=0) == 1
    assert store.record_run_outcome(fetched_new_count=0) == 2
    assert store.record_run_outcome(fetched_new_count=3) == 0
    assert store.record_run_outcome(fetched_new_count=0) == 1
