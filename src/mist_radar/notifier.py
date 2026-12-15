"""Feishu Webhook interactive card notifier with 0-PASS absolute silence."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from mist_radar.models import RunStats, StateEntry

logger = logging.getLogger(__name__)


class FeishuNotifier:
    """Sends aggregated daily research digest cards and operational alert cards to Feishu."""

    def __init__(
        self,
        webhook_url: str,
        *,
        timeout: float = 15.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.webhook_url = webhook_url.strip()
        self.timeout = timeout
        self._http_client = http_client

    def _post_payload(self, payload: dict[str, Any]) -> bool:
        if not self.webhook_url:
            logger.info("FEISHU_WEBHOOK_URL is empty; skipping outbound notification.")
            return False

        if self._http_client is not None:
            resp = self._http_client.post(self.webhook_url, json=payload, timeout=self.timeout)
            resp.raise_for_status()
            return True

        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(self.webhook_url, json=payload)
            resp.raise_for_status()
            return True

    def build_digest_card(
        self,
        entries: list[StateEntry],
        run_date: str,
        stats: RunStats,
    ) -> dict[str, Any]:
        elements: list[dict[str, Any]] = []

        for idx, entry in enumerate(entries, start=1):
            sr = entry.screen_result
            score = sr.score if sr else 0
            category = sr.category if sr else "未分类"
            summary = sr.one_line_summary if sr else ""
            ref_line = f"\n归档位置：`{entry.storage_ref}`" if entry.storage_ref else ""

            md = (
                f"**{idx}. {entry.title}**\n"
                f"来源：{entry.source_name} | 评分：**{score}** | 分类：{category}\n"
                f"摘要：{summary}"
                f"{ref_line}"
            )
            elements.append({"tag": "markdown", "content": md})
            if idx < len(entries):
                elements.append({"tag": "hr"})

        elements.append({"tag": "hr"})
        elements.append(
            {
                "tag": "note",
                "elements": [
                    {
                        "tag": "plain_text",
                        "content": (
                            f"本次运行统计：新增 {stats.fetched_new} | 预过滤拒 "
                            f"{stats.prefilter_rejected} | 粗筛放行 {stats.screen_passed} | "
                            f"归档 {stats.uploaded}"
                        ),
                    }
                ],
            }
        )

        return {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "template": "blue",
                    "title": {
                        "tag": "plain_text",
                        "content": f"📡 Mist Research Radar · {run_date}（放行 {len(entries)} 篇）",
                    },
                },
                "elements": elements,
            },
        }

    def send_daily_digest(
        self,
        entries: list[StateEntry],
        run_date: str,
        stats: RunStats,
    ) -> bool:
        """Send aggregated digest card. Strictly silent (no HTTP call) when `entries` is empty."""
        if not entries:
            logger.info("0 PASS articles for %s; staying strictly silent.", run_date)
            return False

        payload = self.build_digest_card(entries, run_date, stats)
        return self._post_payload(payload)

    def build_ops_alert_card(
        self,
        title: str,
        details: list[str],
        *,
        level: str = "warning",
    ) -> dict[str, Any]:
        template = "red" if level == "error" else "orange"
        bullets = "\n".join(f"- {line}" for line in details if line.strip())
        return {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "template": template,
                    "title": {
                        "tag": "plain_text",
                        "content": f"⚠️ Mist Research Radar 运维告警 · {title}",
                    },
                },
                "elements": [
                    {"tag": "markdown", "content": bullets or "未提供详细告警信息。"},
                ],
            },
        }

    def send_ops_alert(
        self,
        title: str,
        details: list[str],
        *,
        level: str = "warning",
    ) -> bool:
        payload = self.build_ops_alert_card(title, details, level=level)
        return self._post_payload(payload)
