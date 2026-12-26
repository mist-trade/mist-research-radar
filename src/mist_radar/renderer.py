"""Playwright single-file A4 PDF renderer with first-page research metadata header card."""

from __future__ import annotations

import html
import logging
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from playwright.sync_api import sync_playwright

from mist_radar.cleaner import _GENERIC_IMAGE_HEADERS
from mist_radar.models import Article, ScreenResult

logger = logging.getLogger(__name__)

_EASTMONEY_PDF_RE = re.compile(
    r'https?://pdf\.dfcfw\.com/[^\s"\'<>\\]+\.pdf(?:\?[^\s"\'<>\\]*)?',
    re.IGNORECASE,
)


def _is_eastmoney_report_url(url: str) -> bool:
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower().rstrip(".")
    return host == "data.eastmoney.com" and parts.path.startswith("/report/")


def _is_http_url(url: str) -> bool:
    return url.strip().lower().startswith(("http://", "https://"))


def extract_eastmoney_pdf_url(
    article_url: str,
    body_html: str,
    *,
    timeout: float = 10.0,
    http_client: httpx.Client | None = None,
) -> str | None:
    """Best-effort lookup of original pdf.dfcfw.com link for Eastmoney report pages.

    Returns None when the body already contains a pdf.dfcfw.com link, when the URL
    is not a data.eastmoney.com/report/ page, or on any extraction/network error.
    """
    if "pdf.dfcfw.com" in body_html.lower():
        return None
    target_url = article_url.strip()
    if not target_url or not _is_eastmoney_report_url(target_url):
        return None

    try:
        if http_client is not None:
            resp = http_client.get(target_url, headers=_GENERIC_IMAGE_HEADERS, timeout=timeout)
        else:
            with httpx.Client(follow_redirects=True, timeout=timeout) as client:
                resp = client.get(target_url, headers=_GENERIC_IMAGE_HEADERS)
        resp.raise_for_status()
        normalized_text = resp.text.replace("\\/", "/")
        for match in _EASTMONEY_PDF_RE.finditer(normalized_text):
            candidate = match.group(0)
            host = (urlsplit(candidate).hostname or "").lower().rstrip(".")
            if host == "pdf.dfcfw.com":
                return candidate
    except Exception as exc:  # noqa: BLE001
        logger.debug("Skipped Eastmoney PDF extraction for %s: %s", target_url, exc)
    return None


def safe_pdf_filename(article: Article, *, max_title_len: int = 48) -> str:
    """Create a filesystem-safe PDF filename preserving Chinese/ASCII title readability."""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", article.title).strip(" ._")
    if not cleaned:
        cleaned = "untitled"
    if len(cleaned) > max_title_len:
        cleaned = cleaned[:max_title_len].rstrip(" ._")
    source = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", article.source_name).strip(" ._") or "source"
    return f"{source}_{cleaned}_{article.article_id[:8]}.pdf"


def build_printable_html(
    article: Article,
    screen_result: ScreenResult,
    body_html: str,
    *,
    original_pdf_url: str | None = None,
) -> str:
    """Assemble a self-contained A4 printable HTML document with a metadata header card."""
    esc_title = html.escape(article.title)
    esc_source = html.escape(article.source_name)
    esc_author = html.escape(article.author or "未知")
    esc_pub = html.escape(
        article.published_at.strftime("%Y-%m-%d %H:%M UTC") if article.published_at else "未知"
    )
    raw_url = article.canonical_url.strip()
    esc_url = html.escape(raw_url)
    source_link_html = (
        f'<a href="{esc_url}">{esc_url}</a>' if _is_http_url(raw_url) else esc_url
    )
    original_pdf_block = ""
    if original_pdf_url and _is_http_url(original_pdf_url):
        esc_pdf_url = html.escape(original_pdf_url.strip())
        original_pdf_block = (
            f'\n    <div class="meta-url">原版 PDF：<a href="{esc_pdf_url}">{esc_pdf_url}</a></div>'
        )
    esc_category = html.escape(screen_result.category)
    esc_verdict = html.escape(screen_result.verdict.value)
    esc_summary = html.escape(screen_result.one_line_summary)
    esc_reason = html.escape(screen_result.reason)
    esc_model = html.escape(screen_result.model_used or "unknown")

    insights_items = "".join(
        f"<li>{html.escape(item)}</li>" for item in screen_result.key_insights if item.strip()
    )
    insights_block = (
        f'<div class="meta-insights"><strong>核心要点：</strong><ul>{insights_items}</ul></div>'
        if insights_items
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>{esc_title}</title>
  <style>
    @page {{
      size: A4;
      margin: 14mm 12mm 16mm 12mm;
    }}
    * {{
      box-sizing: border-box;
    }}
    body {{
      font-family: "Noto Sans CJK SC", "WenQuanYi Zen Hei", "PingFang SC",
                   "Microsoft YaHei", -apple-system, BlinkMacSystemFont, sans-serif;
      font-size: 10.5pt;
      line-height: 1.72;
      color: #1f2937;
      margin: 0;
      padding: 0;
      word-wrap: break-word;
      overflow-wrap: break-word;
    }}
    .meta-card {{
      border: 1px solid #cbd5e1;
      border-left: 4px solid #2563eb;
      border-radius: 6px;
      background: #f8fafc;
      padding: 14px 16px;
      margin-bottom: 18px;
      page-break-inside: avoid;
    }}
    .meta-title {{
      font-size: 16pt;
      font-weight: 700;
      color: #0f172a;
      margin: 0 0 8px 0;
      line-height: 1.35;
    }}
    .meta-grid {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px 18px;
      font-size: 9pt;
      color: #475569;
      margin-bottom: 10px;
    }}
    .badge {{
      display: inline-block;
      background: #dbeafe;
      color: #1d4ed8;
      font-weight: 600;
      padding: 1px 8px;
      border-radius: 999px;
      font-size: 8.5pt;
    }}
    .meta-summary {{
      font-size: 9.8pt;
      color: #1e293b;
      margin: 6px 0;
    }}
    .meta-insights ul {{
      margin: 4px 0 6px 0;
      padding-left: 18px;
      font-size: 9.3pt;
      color: #334155;
    }}
    .meta-url {{
      font-size: 8pt;
      color: #64748b;
      overflow-wrap: anywhere;
      word-break: break-all;
      margin-top: 6px;
    }}
    .meta-url a {{
      color: #2563eb;
      text-decoration: underline;
      text-underline-offset: 2px;
      overflow-wrap: anywhere;
      word-break: break-all;
    }}
    .article-body {{
      font-size: 10.5pt;
    }}
    .article-body a {{
      color: #2563eb;
      text-decoration: underline;
      text-underline-offset: 2px;
      overflow-wrap: anywhere;
      word-break: break-word;
      visibility: visible !important;
      opacity: 1 !important;
      pointer-events: auto !important;
    }}
    #js_content,
    .rich_media_content,
    .article-body,
    .article-body img {{
      visibility: visible !important;
      opacity: 1 !important;
    }}
    .article-body img {{
      max-width: 100% !important;
      height: auto !important;
      display: block;
      margin: 10px auto;
      page-break-inside: avoid;
    }}
    .article-body pre, .article-body code {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 9pt;
      background: #f1f5f9;
      border-radius: 4px;
    }}
    .article-body pre {{
      padding: 10px;
      white-space: pre-wrap;
      word-break: break-word;
      page-break-inside: avoid;
    }}
    .article-body table {{
      width: 100%;
      border-collapse: collapse;
      margin: 10px 0;
      font-size: 9pt;
    }}
    .article-body th, .article-body td {{
      border: 1px solid #cbd5e1;
      padding: 5px 8px;
      text-align: left;
    }}
    .article-body blockquote {{
      border-left: 3px solid #94a3b8;
      margin: 10px 0;
      padding: 4px 12px;
      color: #475569;
      background: #f8fafc;
    }}
  </style>
</head>
<body>
  <section class="meta-card">
    <h1 class="meta-title">{esc_title}</h1>
    <div class="meta-grid">
      <span class="badge">{esc_verdict} · {screen_result.score}分 · {esc_category}</span>
      <span>来源：{esc_source}</span>
      <span>作者：{esc_author}</span>
      <span>发布：{esc_pub}</span>
      <span>粗筛模型：{esc_model}</span>
    </div>
    <div class="meta-summary"><strong>一句话摘要：</strong>{esc_summary}</div>
    {insights_block}
    <div class="meta-summary"><strong>放行理由：</strong>{esc_reason}</div>
    <div class="meta-url">原文链接：{source_link_html}</div>{original_pdf_block}
  </section>
  <article class="article-body">
    {body_html}
  </article>
</body>
</html>
"""


class PdfRenderer:
    """Renders self-contained article HTML into a single A4 PDF via Playwright Chromium."""

    def __init__(self, *, playwright_channel: str = "") -> None:
        self.playwright_channel = playwright_channel.strip()

    def render_pdf(
        self,
        *,
        article: Article,
        screen_result: ScreenResult,
        inlined_html: str,
        output_path: Path,
    ) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        original_pdf_url = extract_eastmoney_pdf_url(article.url, inlined_html)
        full_html = build_printable_html(
            article,
            screen_result,
            inlined_html,
            original_pdf_url=original_pdf_url,
        )

        launch_kwargs: dict[str, object] = {"headless": True}
        if self.playwright_channel:
            launch_kwargs["channel"] = self.playwright_channel

        with sync_playwright() as p:
            browser = p.chromium.launch(**launch_kwargs)  # type: ignore[arg-type]
            try:
                page = browser.new_page()
                page.set_content(full_html, wait_until="load")
                page.pdf(
                    path=str(output_path),
                    format="A4",
                    print_background=True,
                    prefer_css_page_size=True,
                )
            finally:
                browser.close()

        return output_path
