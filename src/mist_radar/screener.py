"""OpenAI-compatible LLM screener with OpenRouter fallback chain and 3-tier JSON extraction."""

from __future__ import annotations

import json
import logging
import re
import ssl
import time
from dataclasses import dataclass
from typing import Any

import httpx
from openai import APIConnectionError, APITimeoutError, OpenAI
from pydantic import ValidationError

from mist_radar.config import AppSettings, ModelsFileConfig
from mist_radar.models import Article, ScreenResult, ScreenVerdict

logger = logging.getLogger(__name__)

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_CONNECT_RETRY_BACKOFF_SECONDS = 1.5


def _is_connection_or_tls_error(exc: BaseException) -> bool:
    """Return True for transient network/TLS handshake errors worth one retry."""
    if isinstance(exc, APITimeoutError):
        return False
    seen: set[int] = set()
    curr: BaseException | None = exc
    while curr is not None and id(curr) not in seen:
        seen.add(id(curr))
        if isinstance(curr, (APIConnectionError, httpx.ConnectError, ssl.SSLError)):
            return True
        curr = curr.__cause__ or curr.__context__
    return False


def _get_message_field_length(message: Any, field_name: str) -> int:
    """Safely measure optional reasoning field length on OpenAI SDK Message or stub."""
    value = getattr(message, field_name, None)
    if value is None:
        extra = getattr(message, "model_extra", None)
        if isinstance(extra, dict):
            value = extra.get(field_name)
    if value is None:
        return 0
    return len(value) if isinstance(value, str) else len(str(value))


class ScreeningError(RuntimeError):
    """Raised when every model in the fallback chain fails to produce a valid ScreenResult."""


@dataclass(slots=True)
class ModelCheckResult:
    model_id: str
    vendor: str
    ok: bool
    latency_ms: float
    detail: str
    context_length: int = 0


def _is_meta_model_id(model_id: str) -> bool:
    lower = model_id.strip().lower()
    return (
        lower.startswith("meta/")
        or lower.startswith("meta-llama/")
        or ("/llama" in lower and "meta" in lower)
    )


def _scan_balanced_braces(text: str) -> str | None:
    """Find the first balanced JSON object `{...}` respecting string literals and escapes."""
    start = text.find("{")
    if start == -1:
        return None

    depth = 0
    in_string = False
    escape = False

    for idx in range(start, len(text)):
        ch = text[idx]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue

        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : idx + 1]
    return None


def extract_json_object(raw: str) -> dict[str, Any]:
    """Three-tier tolerant JSON object extractor for LLM responses.

    Tier 1: Direct `json.loads` on stripped output.
    Tier 2: Extract JSON object inside Markdown fenced code block.
    Tier 3: Balanced-brace scan from first `{` to matching `}`.
    """
    text = raw.strip()
    if not text:
        raise ValueError("Empty LLM response")

    # Tier 1: Direct JSON parse
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Tier 2: Fenced code block extraction
    for match in _CODE_FENCE_RE.finditer(text):
        candidate = match.group(1).strip()
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    # Tier 3: Balanced-brace object scan
    balanced = _scan_balanced_braces(text)
    if balanced is not None:
        try:
            parsed = json.loads(balanced)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    raise ValueError(f"Unable to extract JSON object from LLM output: {text[:200]!r}")


class OpenRouterScreener:
    """Screens articles via OpenRouter :free fallback chain using the OpenAI SDK."""

    def __init__(
        self,
        settings: AppSettings,
        models_cfg: ModelsFileConfig,
        *,
        screening_prompt: str,
        tombstones_text: str = "",
        min_pass_score: int = 65,
        client: OpenAI | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self.models_cfg = models_cfg
        self.screening_prompt = screening_prompt
        self.tombstones_text = tombstones_text
        self.min_pass_score = min_pass_score
        self._client = client
        self._http_client = http_client

    def _get_client(self) -> OpenAI:
        if self._client is not None:
            return self._client
        if not self.settings.openrouter_api_key:
            raise ScreeningError("OPENROUTER_API_KEY is not configured.")
        self._client = OpenAI(
            api_key=self.settings.openrouter_api_key,
            base_url=self.settings.openrouter_base_url,
            timeout=self.models_cfg.timeout_seconds,
            max_retries=0,
            default_headers={
                "HTTP-Referer": self.settings.openrouter_http_referer,
                "X-Title": self.settings.openrouter_app_title,
            },
        )
        return self._client

    def _build_extra_body(self) -> dict[str, Any] | None:
        effort = self.models_cfg.reasoning_effort
        if effort is None:
            return None
        normalized = effort.strip()
        if not normalized or normalized.lower() == "none":
            return None
        return {"reasoning": {"effort": normalized}}

    def _build_messages(self, article: Article, markdown_text: str) -> list[dict[str, str]]:
        system_parts = [self.screening_prompt.strip()]
        if self.tombstones_text.strip():
            system_parts.append(
                "\n\n---\n## 历史证伪墓碑库（对照检查）\n\n" + self.tombstones_text.strip()
            )
        system_content = "".join(system_parts)

        published = article.published_at.isoformat() if article.published_at else "未知"
        user_content = (
            f"标题: {article.title}\n"
            f"来源: {article.source_name}\n"
            f"作者: {article.author or '未知'}\n"
            f"发布时间: {published}\n"
            f"链接: {article.canonical_url}\n\n"
            f"--- 正文内容 ---\n{markdown_text}"
        )
        return [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_content},
        ]

    def screen(self, article: Article, markdown_text: str) -> ScreenResult:
        if not self.models_cfg.models:
            raise ScreeningError("No screening models configured in models.yaml.")

        client = self._get_client()
        messages = self._build_messages(article, markdown_text)
        extra_body = self._build_extra_body()
        errors: list[str] = []

        for model_entry in self.models_cfg.models:
            model_id = model_entry.id
            request_kwargs: dict[str, Any] = {
                "model": model_id,
                "messages": messages,
                "temperature": self.models_cfg.temperature,
                "max_tokens": self.models_cfg.max_tokens,
            }
            if extra_body is not None:
                request_kwargs["extra_body"] = extra_body

            for attempt in range(2):
                try:
                    response = client.chat.completions.create(**request_kwargs)
                    content = ""
                    choice = response.choices[0] if response.choices else None
                    if choice is not None and choice.message.content:
                        content = choice.message.content

                    if not content.strip():
                        finish_reason = getattr(choice, "finish_reason", None)
                        usage = getattr(response, "usage", None)
                        msg_obj = getattr(choice, "message", None)
                        reasoning_len = _get_message_field_length(msg_obj, "reasoning")
                        reasoning_content_len = _get_message_field_length(
                            msg_obj, "reasoning_content"
                        )
                        logger.warning(
                            "Empty LLM content from %s: finish_reason=%r usage=%r "
                            "reasoning_len=%d reasoning_content_len=%d",
                            model_id,
                            finish_reason,
                            usage,
                            reasoning_len,
                            reasoning_content_len,
                        )

                    payload = extract_json_object(content)
                    result = ScreenResult.model_validate(payload)
                    result.model_used = model_id

                    if result.verdict == ScreenVerdict.PASS and result.score < self.min_pass_score:
                        result.verdict = ScreenVerdict.REJECT
                        result.reason = (
                            f"{result.reason} [Score {result.score} < min_pass_score "
                            f"{self.min_pass_score}]"
                        ).strip()

                    return result
                except (ValueError, ValidationError) as exc:
                    msg = f"{model_id}: parse/validation error: {exc}"
                    logger.warning("Screening fallback triggered (%s)", msg)
                    errors.append(msg)
                    break
                except Exception as exc:  # noqa: BLE001
                    if attempt == 0 and _is_connection_or_tls_error(exc):
                        logger.warning(
                            "Transient connection/TLS error on %s (%s); retrying once in %.1fs",
                            model_id,
                            exc,
                            _CONNECT_RETRY_BACKOFF_SECONDS,
                        )
                        time.sleep(_CONNECT_RETRY_BACKOFF_SECONDS)
                        continue
                    msg = f"{model_id}: API error: {exc}"
                    logger.warning("Screening fallback triggered (%s)", msg)
                    errors.append(msg)
                    break

        raise ScreeningError("All configured models failed: " + " | ".join(errors))

    def check_models(self, *, live: bool = False) -> list[ModelCheckResult]:
        """Verify availability of OpenRouter :free non-Meta models (keyless catalog or live)."""
        results: list[ModelCheckResult] = []

        if not live:
            models_url = self.settings.openrouter_base_url.rstrip("/") + "/models"
            configured_ids = {entry.id for entry in self.models_cfg.models}
            started = time.perf_counter()
            raw_models: list[dict[str, Any]] = []
            list_error: str | None = None
            try:
                if self._http_client is not None:
                    resp = self._http_client.get(models_url, timeout=15.0)
                else:
                    with httpx.Client(timeout=15.0, follow_redirects=True) as http:
                        resp = http.get(models_url)
                resp.raise_for_status()
                payload = resp.json()
                data = payload.get("data", []) if isinstance(payload, dict) else []
                if isinstance(data, list):
                    raw_models = [m for m in data if isinstance(m, dict)]
            except Exception as exc:  # noqa: BLE001
                list_error = str(exc)
            elapsed_ms = (time.perf_counter() - started) * 1000.0

            if list_error is not None:
                return [
                    ModelCheckResult(
                        model_id="openrouter/catalog",
                        vendor="openrouter",
                        ok=False,
                        latency_ms=elapsed_ms,
                        detail=f"Failed to fetch {models_url}: {list_error}",
                    )
                ]

            candidates: list[tuple[int, str, str]] = []
            for item in raw_models:
                mid = str(item.get("id") or "").strip()
                if ":free" not in mid or _is_meta_model_id(mid):
                    continue
                ctx_raw = item.get("context_length")
                ctx = int(ctx_raw) if isinstance(ctx_raw, int | float) else 0
                vendor = mid.split("/", 1)[0] if "/" in mid else "unknown"
                candidates.append((ctx, mid, vendor))

            candidates.sort(key=lambda row: (-row[0], row[1]))
            for ctx, mid, vendor in candidates:
                in_cfg = " [configured]" if mid in configured_ids else ""
                results.append(
                    ModelCheckResult(
                        model_id=mid,
                        vendor=vendor,
                        ok=True,
                        latency_ms=elapsed_ms,
                        detail=f"ctx={ctx:,}{in_cfg}",
                        context_length=ctx,
                    )
                )
            return results

        # Live minimal probe per configured model (requires OPENROUTER_API_KEY)
        client = self._get_client()
        for entry in self.models_cfg.models:
            started = time.perf_counter()
            try:
                resp = client.chat.completions.create(
                    model=entry.id,
                    messages=[
                        {"role": "user", "content": 'Reply strictly with JSON: {"ok": true}'}
                    ],
                    temperature=0.0,
                    max_tokens=24,
                )
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                content = ""
                if resp.choices and resp.choices[0].message.content:
                    content = resp.choices[0].message.content.strip()
                results.append(
                    ModelCheckResult(
                        model_id=entry.id,
                        vendor=entry.vendor,
                        ok=bool(content),
                        latency_ms=elapsed_ms,
                        detail=f"OK ({content[:40]})" if content else "Empty response",
                    )
                )
            except Exception as exc:  # noqa: BLE001
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                results.append(
                    ModelCheckResult(
                        model_id=entry.id,
                        vendor=entry.vendor,
                        ok=False,
                        latency_ms=elapsed_ms,
                        detail=str(exc),
                    )
                )
        return results
