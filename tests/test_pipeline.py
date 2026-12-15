"""End-to-end and resumability tests for ResearchRadarPipeline."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from mist_radar.adapters import WeChatRssAdapter
from mist_radar.config import (
    AppSettings,
    FeedConfig,
    ModelsFileConfig,
    PrefilterRulesConfig,
    RulesFileConfig,
    RuntimeConfig,
    SentinelConfig,
)
from mist_radar.models import (
    Article,
    RunStats,
    ScreenResult,
    ScreenVerdict,
    SourceType,
    StageStatus,
    StateEntry,
)
from mist_radar.pipeline import ResearchRadarPipeline
from mist_radar.state import StateStore
from mist_radar.storage import LocalDirStorage

FIXTURE_RSS = Path(__file__).parent / "fixtures" / "sample_wechat_rss.xml"


class _StaticXmlWeChatAdapter(WeChatRssAdapter):
    def __init__(self, xml_text: str) -> None:
        super().__init__("http://we-mp-rss:8001")
        self._xml_text = xml_text

    def fetch(self, feed: FeedConfig, since: datetime | None = None) -> list[Article]:
        return self.parse_xml(self._xml_text, feed, since=since)


class _StubScreener:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def screen(self, article: Article, markdown_text: str) -> ScreenResult:
        self.calls.append(article.article_id)
        return ScreenResult(
            verdict=ScreenVerdict.PASS,
            score=86,
            category="择时风控",
            one_line_summary="基于订单流失衡与动态波动率的择时实证",
            key_insights=["MedTR60动态路由", "严格扣除交易成本"],
            reason="具备样本外实证与可执行机制",
            model_used="deepseek/deepseek-chat-v3-0324:free",
        )


class _StubRenderer:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def render_pdf(
        self,
        *,
        article: Article,
        screen_result: ScreenResult,
        inlined_html: str,
        output_path: Path,
    ) -> Path:
        self.calls.append(article.article_id)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"%PDF-1.4\n%stub\n")
        return output_path


class _SpyNotifier:
    def __init__(self) -> None:
        self.digests: list[list[StateEntry]] = []
        self.ops_alerts: list[tuple[str, list[str], str]] = []

    def send_daily_digest(
        self, entries: list[StateEntry], run_date: str, stats: RunStats
    ) -> bool:
        if not entries:
            return False
        self.digests.append(entries)
        return True

    def send_ops_alert(self, title: str, details: list[str], *, level: str = "warning") -> bool:
        self.ops_alerts.append((title, details, level))
        return True


def _build_runtime(tmp_path: Path, *, empty_threshold: int = 3) -> RuntimeConfig:
    return RuntimeConfig(
        settings=AppSettings(
            data_dir=tmp_path / "data",
            local_output_dir=tmp_path / "output",
            storage_backend="local",
        ),
        feeds=[FeedConfig(name="demo-quant", type=SourceType.WECHAT, url="/feed/demo.rss")],
        models=ModelsFileConfig(),
        rules=RulesFileConfig(
            start_date=datetime(2026, 1, 1, tzinfo=UTC).date(),
            lookback_days=7,
            prefilter=PrefilterRulesConfig(
                min_char_count=120,
                title_blacklist_regex=[r"(?i)(抽奖|福利)"],
            ),
            sentinel=SentinelConfig(consecutive_empty_runs_threshold=empty_threshold),
        ),
        tombstones_text="",
        screening_prompt="system",
    )


def test_pipeline_end_to_end_and_idempotent_rerun(tmp_path: Path) -> None:
    runtime = _build_runtime(tmp_path)
    xml_text = FIXTURE_RSS.read_text(encoding="utf-8")
    screener = _StubScreener()
    renderer = _StubRenderer()
    notifier = _SpyNotifier()
    storage = LocalDirStorage(runtime.settings.local_output_dir)

    pipeline = ResearchRadarPipeline(
        runtime,
        adapters={SourceType.WECHAT: _StaticXmlWeChatAdapter(xml_text)},
        screener=screener,  # type: ignore[arg-type]
        renderer=renderer,  # type: ignore[arg-type]
        storage=storage,
        notifier=notifier,  # type: ignore[arg-type]
        image_inliner=lambda html: html,
    )

    now = datetime(2026, 12, 15, 8, 0, tzinfo=UTC)
    stats = pipeline.run_once(now=now)

    # 3 valid articles in window: 1 blacklisted, 1 too short, 1 passed
    assert stats.fetched_new == 3
    assert stats.prefilter_rejected == 2
    assert stats.screen_passed == 1
    assert stats.rendered == 1
    assert stats.uploaded == 1
    assert stats.notified == 1
    assert len(notifier.digests) == 1
    assert len(notifier.ops_alerts) == 0

    # Verify PDF landed in local storage under YYYY-MM-DD
    archived_pdfs = list((tmp_path / "output" / "2026-12-15").glob("*.pdf"))
    assert len(archived_pdfs) == 1

    # Second run on same RSS should be completely idempotent (0 new, 0 extra LLM/PDF/notify)
    stats2 = pipeline.run_once(now=now)
    assert stats2.fetched_new == 0
    assert stats2.notified == 0
    assert len(screener.calls) == 1
    assert len(renderer.calls) == 1
    assert len(notifier.digests) == 1


def test_pipeline_resumes_from_rendered_stage_without_rescreening(tmp_path: Path) -> None:
    runtime = _build_runtime(tmp_path)
    state = StateStore(runtime.settings.data_dir / "state.json")

    # Pre-seed an already-rendered PDF from an interrupted previous run
    pdf_file = runtime.settings.data_dir / "pdfs" / "2026-12-15" / "resumed.pdf"
    pdf_file.parent.mkdir(parents=True, exist_ok=True)
    pdf_file.write_bytes(b"%PDF-1.4\n%resumed\n")

    art = Article(
        article_id="resume-001",
        source_name="demo-quant",
        source_type=SourceType.WECHAT,
        title="断点续跑测试研报",
        url="https://mp.weixin.qq.com/s/resume1",
        canonical_url="https://mp.weixin.qq.com/s/resume1",
    )
    state.upsert_fetched(art)
    state.transition(
        art.article_id,
        StageStatus.RENDERED,
        screen_result=ScreenResult(verdict=ScreenVerdict.PASS, score=90, reason="ok"),
        pdf_path=str(pdf_file),
    )

    screener = _StubScreener()
    renderer = _StubRenderer()
    notifier = _SpyNotifier()

    pipeline = ResearchRadarPipeline(
        runtime,
        state_store=state,
        adapters={SourceType.WECHAT: _StaticXmlWeChatAdapter("<rss><channel></channel></rss>")},
        screener=screener,  # type: ignore[arg-type]
        renderer=renderer,  # type: ignore[arg-type]
        storage=LocalDirStorage(runtime.settings.local_output_dir),
        notifier=notifier,  # type: ignore[arg-type]
        image_inliner=lambda html: html,
    )

    stats = pipeline.run_once(now=datetime(2026, 12, 15, 8, 0, tzinfo=UTC))
    assert stats.uploaded == 1
    assert stats.notified == 1
    assert len(screener.calls) == 0
    assert len(renderer.calls) == 0
    assert state.get("resume-001") is not None
    assert state.get("resume-001").stage == StageStatus.NOTIFIED  # type: ignore[union-attr]


def test_pipeline_triggers_ops_sentinel_on_consecutive_empty_runs(tmp_path: Path) -> None:
    runtime = _build_runtime(tmp_path, empty_threshold=2)
    notifier = _SpyNotifier()

    pipeline = ResearchRadarPipeline(
        runtime,
        adapters={SourceType.WECHAT: _StaticXmlWeChatAdapter("<rss><channel></channel></rss>")},
        screener=_StubScreener(),  # type: ignore[arg-type]
        renderer=_StubRenderer(),  # type: ignore[arg-type]
        storage=LocalDirStorage(runtime.settings.local_output_dir),
        notifier=notifier,  # type: ignore[arg-type]
        image_inliner=lambda html: html,
    )

    now = datetime(2026, 12, 15, 8, 0, tzinfo=UTC)
    pipeline.run_once(now=now)
    assert len(notifier.ops_alerts) == 0

    pipeline.run_once(now=now)
    assert len(notifier.ops_alerts) == 1
    assert "连续 2 次运行新增文章为 0" in notifier.ops_alerts[0][1][0]
