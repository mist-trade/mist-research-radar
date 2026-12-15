"""Unit tests for FeishuNotifier including 0-PASS absolute silence."""

from __future__ import annotations

import json

import httpx

from mist_radar.models import RunStats, ScreenResult, ScreenVerdict, StageStatus, StateEntry
from mist_radar.notifier import FeishuNotifier


def test_notifier_zero_pass_is_strictly_silent() -> None:
    calls: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"code": 0})

    hook_url = "https://open.feishu.cn/open-apis/bot/v2/hook/demo"
    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        notifier = FeishuNotifier(hook_url, http_client=client)
        sent = notifier.send_daily_digest([], "2026-12-15", RunStats(run_date="2026-12-15"))

    assert sent is False
    assert len(calls) == 0


def test_notifier_sends_aggregated_digest_and_ops_alert() -> None:
    payloads: list[dict[str, object]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"code": 0})

    entry = StateEntry(
        article_id="art-1",
        canonical_url="https://mp.weixin.qq.com/s/demo",
        title="动态波动率路由实证",
        source_name="quant-feed",
        stage=StageStatus.UPLOADED,
        storage_ref="https://drive.google.com/file/d/abc/view",
        screen_result=ScreenResult(
            verdict=ScreenVerdict.PASS,
            score=88,
            category="择时风控",
            one_line_summary="动态离场显著降低回撤",
            key_insights=["MedTR60"],
            reason="样本外稳健",
        ),
    )

    hook_url = "https://open.feishu.cn/open-apis/bot/v2/hook/demo"
    stats = RunStats(run_date="2026-12-15", uploaded=1)
    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        notifier = FeishuNotifier(hook_url, http_client=client)
        assert notifier.send_daily_digest([entry], "2026-12-15", stats)
        assert notifier.send_ops_alert("登录态过期", ["连续 3 次新增为 0"], level="error")

    assert len(payloads) == 2
    assert payloads[0]["msg_type"] == "interactive"
    assert payloads[1]["msg_type"] == "interactive"
