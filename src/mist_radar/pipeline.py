"""Five-stage resumable orchestration pipeline and optional local cron scheduler."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from mist_radar.adapters import (
    GenericWebAdapter,
    NativePdfAdapter,
    SourceAdapter,
    WeChatRssAdapter,
)
from mist_radar.cleaner import html_to_markdown, inline_wechat_images
from mist_radar.config import RuntimeConfig
from mist_radar.models import (
    Article,
    RunStats,
    ScreenVerdict,
    SourceType,
    StageStatus,
)
from mist_radar.notifier import FeishuNotifier
from mist_radar.prefilter import Prefilter
from mist_radar.renderer import PdfRenderer, safe_pdf_filename
from mist_radar.screener import OpenRouterScreener, ScreeningError
from mist_radar.state import StateStore
from mist_radar.storage import GoogleDriveStorage, LocalDirStorage, StorageBackend

logger = logging.getLogger(__name__)


def build_default_adapters(runtime: RuntimeConfig) -> dict[SourceType, SourceAdapter]:
    return {
        SourceType.WECHAT: WeChatRssAdapter(runtime.settings.we_mp_rss_base_url),
        SourceType.GENERIC_WEB: GenericWebAdapter(),
        SourceType.NATIVE_PDF: NativePdfAdapter(),
    }


def build_default_storage(runtime: RuntimeConfig) -> StorageBackend:
    if runtime.settings.storage_backend == "gdrive":
        return GoogleDriveStorage(
            token_file=runtime.settings.gdrive_token_file,
            root_folder_name=runtime.settings.gdrive_root_folder,
        )
    return LocalDirStorage(runtime.settings.local_output_dir)


class ResearchRadarPipeline:
    """Five-stage resumable pipeline: Ingest -> Prefilter -> Screen -> Render/Store -> Notify."""

    def __init__(
        self,
        runtime: RuntimeConfig,
        *,
        state_store: StateStore | None = None,
        adapters: dict[SourceType, SourceAdapter] | None = None,
        screener: OpenRouterScreener | None = None,
        renderer: PdfRenderer | None = None,
        storage: StorageBackend | None = None,
        notifier: FeishuNotifier | None = None,
        image_inliner: Callable[[str], str] = inline_wechat_images,
    ) -> None:
        self.runtime = runtime
        self.state = state_store or StateStore(runtime.settings.data_dir / "state.json")
        self.adapters = adapters or build_default_adapters(runtime)
        self.prefilter = Prefilter(runtime.rules.prefilter)
        self.screener = screener or OpenRouterScreener(
            runtime.settings,
            runtime.models,
            screening_prompt=runtime.screening_prompt,
            tombstones_text=runtime.tombstones_text,
            min_pass_score=runtime.rules.screening.min_pass_score,
        )
        self.renderer = renderer or PdfRenderer(
            playwright_channel=runtime.settings.playwright_channel
        )
        self.storage = storage or build_default_storage(runtime)
        self.notifier = notifier or FeishuNotifier(runtime.settings.feishu_webhook_url)
        self.image_inliner = image_inliner

    def _current_now(self) -> datetime:
        try:
            tz = ZoneInfo(self.runtime.settings.tz)
        except Exception:  # noqa: BLE001
            tz = ZoneInfo("UTC")
        return datetime.now(tz)

    def run_once(self, *, dry_run: bool = False, now: datetime | None = None) -> RunStats:
        ref_now = now or self._current_now()
        run_date = ref_now.strftime("%Y-%m-%d")
        since = self.runtime.rules.effective_since(ref_now)
        enabled_feeds = [f for f in self.runtime.feeds if f.enabled]

        stats = RunStats(run_date=run_date, feeds_total=len(enabled_feeds))
        article_map: dict[str, Article] = {}

        # ------------------------------------------------------------------
        # Stage 1: Ingest
        # ------------------------------------------------------------------
        for feed in enabled_feeds:
            adapter = self.adapters.get(feed.type)
            if adapter is None:
                msg = f"No adapter registered for source type '{feed.type}' (feed={feed.name})"
                logger.error(msg)
                stats.feeds_failed += 1
                stats.errors.append(msg)
                continue
            try:
                articles = adapter.fetch(feed, since=since)
            except Exception as exc:  # noqa: BLE001
                msg = f"Feed '{feed.name}' fetch failed: {exc}"
                logger.error(msg)
                stats.feeds_failed += 1
                stats.errors.append(msg)
                continue

            for article in articles:
                if self.state.is_terminal(article.article_id):
                    continue
                existing = self.state.get(article.article_id)
                if existing is None:
                    self.state.upsert_fetched(article)
                    stats.fetched_new += 1
                else:
                    stats.resumed += 1
                article_map[article.article_id] = article

        # ------------------------------------------------------------------
        # Stage 2: Clean & Zero-Cost Prefilter
        # ------------------------------------------------------------------
        to_screen: list[tuple[Article, str]] = []
        for article_id, article in article_map.items():
            entry = self.state.get(article_id)
            if entry is None:
                continue
            needs_prefilter = entry.stage == StageStatus.FETCHED or (
                entry.stage == StageStatus.FAILED and entry.screen_result is None
            )
            if not needs_prefilter:
                continue

            markdown_text = html_to_markdown(
                article.raw_html or article.summary,
                max_chars=self.runtime.rules.prefilter.max_screening_input_chars,
            )
            pf_result = self.prefilter.evaluate(title=article.title, markdown_text=markdown_text)
            if not pf_result.passed:
                self.state.transition(
                    article_id,
                    StageStatus.PREFILTER_REJECTED,
                    error=pf_result.reason,
                )
                stats.prefilter_rejected += 1
                continue

            to_screen.append((article, markdown_text))

        # ------------------------------------------------------------------
        # Stage 3: LLM Screening (OpenRouter fallback chain + tombstones)
        # ------------------------------------------------------------------
        for article, markdown_text in to_screen:
            try:
                screen_result = self.screener.screen(article, markdown_text)
            except ScreeningError as exc:
                msg = f"Screening failed for '{article.title}': {exc}"
                logger.error(msg)
                self.state.transition(article.article_id, StageStatus.FAILED, error=str(exc))
                stats.screen_failed += 1
                stats.errors.append(msg)
                continue

            if screen_result.verdict == ScreenVerdict.PASS:
                self.state.transition(
                    article.article_id,
                    StageStatus.SCREEN_PASSED,
                    screen_result=screen_result,
                )
                stats.screen_passed += 1
            else:
                self.state.transition(
                    article.article_id,
                    StageStatus.SCREEN_REJECTED,
                    screen_result=screen_result,
                )
                stats.screen_rejected += 1

        # ------------------------------------------------------------------
        # Stage 4: Render A4 PDF & Upload to Storage
        # ------------------------------------------------------------------
        if not dry_run:
            # 4a: Render SCREEN_PASSED entries that have article HTML available
            for entry in self.state.entries_in_stages({StageStatus.SCREEN_PASSED}):
                article = article_map.get(entry.article_id)
                if article is None or entry.screen_result is None:
                    continue
                try:
                    inlined_html = self.image_inliner(article.raw_html or article.summary)
                    filename = safe_pdf_filename(article)
                    pdf_path = self.runtime.settings.data_dir / "pdfs" / run_date / filename
                    self.renderer.render_pdf(
                        article=article,
                        screen_result=entry.screen_result,
                        inlined_html=inlined_html,
                        output_path=pdf_path,
                    )
                    self.state.transition(
                        entry.article_id,
                        StageStatus.RENDERED,
                        pdf_path=str(pdf_path),
                    )
                    stats.rendered += 1
                except Exception as exc:  # noqa: BLE001
                    msg = f"PDF render failed for '{entry.title}': {exc}"
                    logger.error(msg)
                    self.state.transition(
                        entry.article_id,
                        StageStatus.SCREEN_PASSED,
                        error=msg,
                    )
                    stats.errors.append(msg)

            # 4b: Upload RENDERED entries (supports resuming already-rendered PDFs)
            for entry in self.state.entries_in_stages({StageStatus.RENDERED}):
                if not entry.pdf_path:
                    continue
                pdf_file = Path(entry.pdf_path)
                if not pdf_file.exists():
                    msg = f"Rendered PDF missing on disk for '{entry.title}': {pdf_file}"
                    logger.error(msg)
                    stats.errors.append(msg)
                    continue
                try:
                    storage_ref = self.storage.upload(pdf_file, run_date, pdf_file.name)
                    self.state.transition(
                        entry.article_id,
                        StageStatus.UPLOADED,
                        storage_ref=storage_ref,
                    )
                    stats.uploaded += 1
                except Exception as exc:  # noqa: BLE001
                    msg = f"Storage upload failed for '{entry.title}': {exc}"
                    logger.error(msg)
                    self.state.transition(
                        entry.article_id,
                        StageStatus.RENDERED,
                        error=msg,
                    )
                    stats.errors.append(msg)

        # ------------------------------------------------------------------
        # Stage 5: Notify (0 PASS absolute silence) + Ops Sentinel
        # ------------------------------------------------------------------
        if not dry_run:
            uploaded_entries = self.state.entries_in_stages({StageStatus.UPLOADED})
            if uploaded_entries:
                try:
                    self.notifier.send_daily_digest(uploaded_entries, run_date, stats)
                    for entry in uploaded_entries:
                        self.state.transition(entry.article_id, StageStatus.NOTIFIED)
                    stats.notified = len(uploaded_entries)
                except Exception as exc:  # noqa: BLE001
                    msg = f"Feishu digest notification failed: {exc}"
                    logger.error(msg)
                    stats.errors.append(msg)

            consecutive_empty = self.state.record_run_outcome(fetched_new_count=stats.fetched_new)
            self._evaluate_ops_sentinel(
                stats=stats,
                enabled_feed_count=len(enabled_feeds),
                consecutive_empty=consecutive_empty,
            )

        return stats

    def _evaluate_ops_sentinel(
        self,
        *,
        stats: RunStats,
        enabled_feed_count: int,
        consecutive_empty: int,
    ) -> None:
        sentinel = self.runtime.rules.sentinel
        alerts: list[str] = []
        level = "warning"

        if (
            enabled_feed_count > 0
            and consecutive_empty >= sentinel.consecutive_empty_runs_threshold
        ):
            threshold = sentinel.consecutive_empty_runs_threshold
            alerts.append(
                f"连续 {consecutive_empty} 次运行新增文章为 0（阈值 {threshold}）。"
                "请检查 we-mp-rss 公众号登录态是否过期，可运行 scripts/login_rss 扫码续期。"
            )

        if sentinel.alert_on_feed_errors and stats.feeds_failed > 0:
            level = "error"
            alerts.append(f"本次有 {stats.feeds_failed}/{stats.feeds_total} 个订阅源抓取失败。")

        if sentinel.alert_on_all_models_failed and stats.screen_failed > 0:
            level = "error"
            alerts.append(f"本次有 {stats.screen_failed} 篇文章在全部粗筛模型回退链上均失败。")

        if not alerts:
            return

        for err in stats.errors[:5]:
            alerts.append(f"错误摘要：{err}")

        try:
            self.notifier.send_ops_alert("每日巡检异常", alerts, level=level)
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to send Feishu ops alert: %s", exc)


def run_local_scheduler(runtime: RuntimeConfig, *, cron_expr: str = "0 8 * * *") -> None:
    """Optional in-process cron scheduler for local non-Docker debugging."""
    pipeline = ResearchRadarPipeline(runtime)
    scheduler = BlockingScheduler(timezone=runtime.settings.tz)
    trigger = CronTrigger.from_crontab(cron_expr, timezone=runtime.settings.tz)

    def _job() -> None:
        logger.info("Scheduled run triggered (cron=%s)", cron_expr)
        stats = pipeline.run_once()
        logger.info("Scheduled run finished: %s", stats.model_dump_json())

    scheduler.add_job(_job, trigger=trigger, id="mist_radar_daily", replace_existing=True)
    logger.info("Starting local scheduler with cron='%s' (tz=%s)", cron_expr, runtime.settings.tz)
    scheduler.start()
