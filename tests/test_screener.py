"""Unit tests for OpenRouterScreener, 3-tier JSON extraction, and fallback chain."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from openai import APIConnectionError, APITimeoutError
from pydantic import ValidationError

from mist_radar.config import AppSettings, ModelEntry, ModelsFileConfig
from mist_radar.models import Article, ScreenVerdict, SourceType
from mist_radar.screener import OpenRouterScreener, ScreeningError, extract_json_object


def _make_article() -> Article:
    return Article(
        article_id="art-screen-1",
        source_name="quant-feed",
        source_type=SourceType.WECHAT,
        title="动态波动率择时实证",
        url="https://mp.weixin.qq.com/s/test",
        canonical_url="https://mp.weixin.qq.com/s/test",
    )


def test_extract_json_object_three_tiers() -> None:
    # Tier 1: Direct JSON
    t1 = extract_json_object('{"verdict": "PASS", "score": 88}')
    assert t1["verdict"] == "PASS"

    # Tier 2: Fenced code block
    t2 = extract_json_object(
        'Here is my evaluation:\n```json\n{"verdict": "REJECT", "score": 20}\n```'
    )
    assert t2["verdict"] == "REJECT"

    # Tier 3: Balanced braces surrounded by prose and containing braces inside strings
    raw_t3 = (
        'Thinking... {"verdict": "PASS", "score": 76, '
        '"reason": "Contains {braces} and \\"quotes\\" safely"} trailing text.'
    )
    t3 = extract_json_object(raw_t3)
    assert t3["score"] == 76
    assert "{braces}" in t3["reason"]

    with pytest.raises(ValueError):
        extract_json_object("no json at all")


def test_meta_models_are_rejected_by_config() -> None:
    with pytest.raises(ValidationError):
        ModelEntry(id="meta-llama/llama-3.3-70b-instruct:free", vendor="meta")


class _FakeCompletions:
    def __init__(self, responses: dict[str, Any]) -> None:
        self._responses = responses
        self.called_models: list[str] = []
        self.call_kwargs: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        model = str(kwargs["model"])
        self.called_models.append(model)
        self.call_kwargs.append(kwargs)
        outcome = self._responses[model]
        if isinstance(outcome, list):
            outcome = outcome.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, SimpleNamespace):
            return outcome
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=outcome))]
        )


class _FakeModelsApi:
    def __init__(self, available: list[str]) -> None:
        self._available = available

    def list(self) -> Any:
        return SimpleNamespace(data=[SimpleNamespace(id=mid) for mid in self._available])


class _FakeOpenAIClient:
    def __init__(self, responses: dict[str, Any], available: list[str] | None = None) -> None:
        self.completions = _FakeCompletions(responses)
        self.chat = SimpleNamespace(completions=self.completions)
        self.models = _FakeModelsApi(available or [])


def test_screener_fallback_chain_and_min_score_guard() -> None:
    models_cfg = ModelsFileConfig(
        models=[
            ModelEntry(id="deepseek/deepseek-chat-v3-0324:free", vendor="deepseek"),
            ModelEntry(id="qwen/qwen3-235b-a22b:free", vendor="alibaba-qwen"),
            ModelEntry(id="google/gemma-3-27b-it:free", vendor="google"),
        ]
    )
    fake_client = _FakeOpenAIClient(
        {
            "deepseek/deepseek-chat-v3-0324:free": RuntimeError("429 Too Many Requests"),
            "qwen/qwen3-235b-a22b:free": "not valid json output",
            "google/gemma-3-27b-it:free": (
                '```json\n'
                '{"verdict": "PASS", "score": 84, "category": "择时风控", '
                '"one_line_summary": "动态波动率路由有效降低回撤", '
                '"key_insights": ["MedTR60保本", "样本外稳健"], '
                '"tombstone_conflict": null, "reason": "实证完整"}\n'
                '```'
            ),
        }
    )

    screener = OpenRouterScreener(
        AppSettings(openrouter_api_key="sk-test"),
        models_cfg,
        screening_prompt="system prompt",
        min_pass_score=65,
        client=fake_client,  # type: ignore[arg-type]
    )
    result = screener.screen(_make_article(), "量化正文内容")
    assert result.verdict == ScreenVerdict.PASS
    assert result.score == 84
    assert result.model_used == "google/gemma-3-27b-it:free"
    assert fake_client.completions.called_models == [
        "deepseek/deepseek-chat-v3-0324:free",
        "qwen/qwen3-235b-a22b:free",
        "google/gemma-3-27b-it:free",
    ]


def test_screener_downgrades_low_score_pass_and_raises_when_all_fail() -> None:
    models_cfg = ModelsFileConfig(
        models=[ModelEntry(id="qwen/qwen3-235b-a22b:free", vendor="alibaba-qwen")]
    )
    low_score_client = _FakeOpenAIClient(
        {
            "qwen/qwen3-235b-a22b:free": (
                '{"verdict": "PASS", "score": 55, "category": "杂项", '
                '"one_line_summary": "一般", "key_insights": [], "reason": "勉强"}'
            )
        }
    )
    screener = OpenRouterScreener(
        AppSettings(openrouter_api_key="sk-test"),
        models_cfg,
        screening_prompt="sys",
        min_pass_score=65,
        client=low_score_client,  # type: ignore[arg-type]
    )
    result = screener.screen(_make_article(), "正文")
    assert result.verdict == ScreenVerdict.REJECT
    assert "min_pass_score" in result.reason

    fail_client = _FakeOpenAIClient({"qwen/qwen3-235b-a22b:free": RuntimeError("503")})
    failing_screener = OpenRouterScreener(
        AppSettings(openrouter_api_key="sk-test"),
        models_cfg,
        screening_prompt="sys",
        client=fail_client,  # type: ignore[arg-type]
    )
    with pytest.raises(ScreeningError):
        failing_screener.screen(_make_article(), "正文")


def test_check_models_catalog_and_live() -> None:
    models_cfg = ModelsFileConfig(
        models=[
            ModelEntry(id="nvidia/nemotron-3-ultra-550b-a55b:free", vendor="nvidia"),
            ModelEntry(id="google/gemma-4-31b-it:free", vendor="google"),
        ]
    )
    fake_client = _FakeOpenAIClient(
        responses={
            "nvidia/nemotron-3-ultra-550b-a55b:free": '{"ok": true}',
            "google/gemma-4-31b-it:free": RuntimeError("rate limited"),
        }
    )

    def _catalog_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).endswith("/models")
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "meta/muse-ember-1.1:free", "context_length": 1048576},
                    {"id": "meta-llama/llama-3.3-70b-instruct:free", "context_length": 131072},
                    {"id": "google/gemma-4-31b-it:free", "context_length": 262144},
                    {"id": "nvidia/nemotron-3-ultra-550b-a55b:free", "context_length": 1000000},
                    {"id": "openai/gpt-4o", "context_length": 128000},
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(_catalog_handler)) as http_client:
        # Keyless catalog check should work even with empty OPENROUTER_API_KEY
        keyless_screener = OpenRouterScreener(
            AppSettings(openrouter_api_key=""),
            models_cfg,
            screening_prompt="sys",
            http_client=http_client,
        )
        catalog_res = keyless_screener.check_models(live=False)

    assert [r.model_id for r in catalog_res] == [
        "nvidia/nemotron-3-ultra-550b-a55b:free",
        "google/gemma-4-31b-it:free",
    ]
    assert catalog_res[0].context_length == 1000000
    assert "[configured]" in catalog_res[0].detail

    live_screener = OpenRouterScreener(
        AppSettings(openrouter_api_key="sk-test"),
        models_cfg,
        screening_prompt="sys",
        client=fake_client,  # type: ignore[arg-type]
    )
    live_res = live_screener.check_models(live=True)
    assert [r.ok for r in live_res] == [True, False]


def test_screener_reasoning_effort_passthrough() -> None:
    valid_json = (
        '{"verdict": "PASS", "score": 82, "category": "资产配置", '
        '"one_line_summary": "ETF波动率目标配置", "key_insights": ["无杠杆"], "reason": "白盒"}'
    )
    model_id = "nvidia/nemotron-3.5-lightning:free"

    # Default ("low") sends extra_body.reasoning.effort
    default_cfg = ModelsFileConfig(models=[ModelEntry(id=model_id, vendor="nvidia")])
    client_default = _FakeOpenAIClient({model_id: valid_json})
    OpenRouterScreener(
        AppSettings(openrouter_api_key="sk-test"),
        default_cfg,
        screening_prompt="sys",
        client=client_default,  # type: ignore[arg-type]
    ).screen(_make_article(), "正文")
    assert client_default.completions.call_kwargs[0]["extra_body"] == {
        "reasoning": {"effort": "low"}
    }

    # "none" and None omit extra_body
    for effort in ("none", None):
        cfg = ModelsFileConfig(
            reasoning_effort=effort,
            models=[ModelEntry(id=model_id, vendor="nvidia")],
        )
        client_omit = _FakeOpenAIClient({model_id: valid_json})
        OpenRouterScreener(
            AppSettings(openrouter_api_key="sk-test"),
            cfg,
            screening_prompt="sys",
            client=client_omit,  # type: ignore[arg-type]
        ).screen(_make_article(), "正文")
        assert "extra_body" not in client_omit.completions.call_kwargs[0]


def test_screener_single_retry_on_connection_error_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("mist_radar.screener.time.sleep", lambda s: sleeps.append(s))

    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    conn_err = APIConnectionError(request=req)
    timeout_err = APITimeoutError(request=req)
    valid_json = (
        '{"verdict": "PASS", "score": 80, "category": "择时风控", '
        '"one_line_summary": "ok", "key_insights": [], "reason": "ok"}'
    )

    models_cfg = ModelsFileConfig(
        models=[
            ModelEntry(id="model/retry-ok:free", vendor="v1"),
            ModelEntry(id="model/fallback:free", vendor="v2"),
        ]
    )
    # First model hits transient APIConnectionError once, succeeds on retry
    client_retry_ok = _FakeOpenAIClient(
        {"model/retry-ok:free": [conn_err, valid_json], "model/fallback:free": valid_json}
    )
    res = OpenRouterScreener(
        AppSettings(openrouter_api_key="sk-test"),
        models_cfg,
        screening_prompt="sys",
        client=client_retry_ok,  # type: ignore[arg-type]
    ).screen(_make_article(), "正文")
    assert res.model_used == "model/retry-ok:free"
    assert client_retry_ok.completions.called_models == [
        "model/retry-ok:free",
        "model/retry-ok:free",
    ]
    assert len(sleeps) == 1
    assert 1.0 <= sleeps[0] <= 2.0

    # Timeout should NOT retry on same model; immediately fall back
    sleeps.clear()
    client_timeout = _FakeOpenAIClient(
        {"model/retry-ok:free": timeout_err, "model/fallback:free": valid_json}
    )
    res2 = OpenRouterScreener(
        AppSettings(openrouter_api_key="sk-test"),
        models_cfg,
        screening_prompt="sys",
        client=client_timeout,  # type: ignore[arg-type]
    ).screen(_make_article(), "正文")
    assert res2.model_used == "model/fallback:free"
    assert client_timeout.completions.called_models == [
        "model/retry-ok:free",
        "model/fallback:free",
    ]
    assert sleeps == []


def test_screener_empty_content_logs_diagnostics_and_falls_back(
    caplog: pytest.LogCaptureFixture,
) -> None:
    empty_response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="length",
                message=SimpleNamespace(
                    content="",
                    reasoning="x" * 123,
                    reasoning_content="y" * 45,
                ),
            )
        ],
        usage={"prompt_tokens": 100, "completion_tokens": 4096},
    )
    valid_json = (
        '{"verdict": "PASS", "score": 78, "category": "ETF轮动", '
        '"one_line_summary": "ok", "key_insights": [], "reason": "ok"}'
    )
    models_cfg = ModelsFileConfig(
        models=[
            ModelEntry(id="model/empty:free", vendor="v1"),
            ModelEntry(id="model/ok:free", vendor="v2"),
        ]
    )
    fake_client = _FakeOpenAIClient(
        {"model/empty:free": empty_response, "model/ok:free": valid_json}
    )

    with caplog.at_level(logging.WARNING, logger="mist_radar.screener"):
        res = OpenRouterScreener(
            AppSettings(openrouter_api_key="sk-test"),
            models_cfg,
            screening_prompt="sys",
            client=fake_client,  # type: ignore[arg-type]
        ).screen(_make_article(), "正文")

    assert res.model_used == "model/ok:free"
    assert fake_client.completions.called_models == ["model/empty:free", "model/ok:free"]
    assert "finish_reason='length'" in caplog.text
    assert "reasoning_len=123" in caplog.text
    assert "reasoning_content_len=45" in caplog.text
    assert "completion_tokens" in caplog.text
