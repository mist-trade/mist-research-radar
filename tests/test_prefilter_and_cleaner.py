"""Unit tests for adapters, URL normalization, prefilter, and HTML/image cleaner."""

from __future__ import annotations

import asyncio
import io
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from PIL import Image

from mist_radar.adapters import (
    GenericWebAdapter,
    NativePdfAdapter,
    WeChatRssAdapter,
    normalize_wechat_url,
)
from mist_radar.cleaner import html_to_markdown, inline_wechat_images_async
from mist_radar.config import FeedConfig, PrefilterRulesConfig
from mist_radar.models import Article, ScreenResult, ScreenVerdict, SourceType
from mist_radar.prefilter import Prefilter
from mist_radar.renderer import build_printable_html, extract_eastmoney_pdf_url

FIXTURE_RSS = Path(__file__).parent / "fixtures" / "sample_wechat_rss.xml"


def test_normalize_wechat_url_long_and_short_forms() -> None:
    url_a = (
        "http://mp.weixin.qq.com/s?__biz=MzA=&mid=100&idx=1&sn=abc"
        "&chksm=999&scene=21#rd"
    )
    url_b = (
        "https://mp.weixin.qq.com/s?sn=abc&idx=1&mid=100&__biz=MzA="
        "&mpshare=1#wechat_redirect"
    )
    assert normalize_wechat_url(url_a) == normalize_wechat_url(url_b)
    assert normalize_wechat_url(url_a) == (
        "https://mp.weixin.qq.com/s?__biz=MzA%3D&mid=100&idx=1&sn=abc"
    )

    short_a = "http://mp.weixin.qq.com/s/AbCdEf123?scene=38#rd"
    short_b = "https://mp.weixin.qq.com/s/AbCdEf123/"
    assert normalize_wechat_url(short_a) == "https://mp.weixin.qq.com/s/AbCdEf123"
    assert normalize_wechat_url(short_b) == "https://mp.weixin.qq.com/s/AbCdEf123"


def test_wechat_adapter_parses_dedups_and_filters_since() -> None:
    xml_text = FIXTURE_RSS.read_text(encoding="utf-8")
    adapter = WeChatRssAdapter("http://we-mp-rss:8001")
    feed = FeedConfig(name="demo-quant", type=SourceType.WECHAT, url="/feed/demo.rss")
    since = datetime(2026, 12, 10, tzinfo=UTC)

    articles = adapter.parse_xml(xml_text, feed, since=since)
    # 5 items in XML: 1 duplicate removed, 1 older than `since` removed -> 3 remain
    assert len(articles) == 3
    titles = [a.title for a in articles]
    assert "基于微观订单流失衡与动态波动率路由的A股择时实证研究" in titles
    assert "一年前的历史归档研究文章" not in titles


def test_placeholder_adapters_raise_not_implemented() -> None:
    feed_web = FeedConfig(name="web", type=SourceType.GENERIC_WEB, url="https://example.com/rss")
    feed_pdf = FeedConfig(name="pdf", type=SourceType.NATIVE_PDF, url="https://example.com/p.xml")

    with pytest.raises(NotImplementedError):
        GenericWebAdapter().fetch(feed_web)
    with pytest.raises(NotImplementedError):
        NativePdfAdapter().fetch(feed_pdf)


def test_prefilter_blacklist_and_min_chars() -> None:
    pf = Prefilter(
        PrefilterRulesConfig(
            min_char_count=50,
            title_blacklist_regex=[r"(?i)(抽奖|福利|早报)"],
        )
    )

    res_ad = pf.evaluate(title="转发福利｜抽奖赠书", markdown_text="正文" * 100)
    assert not res_ad.passed
    assert "blacklist" in res_ad.reason

    res_short = pf.evaluate(title="正常研究标题", markdown_text="太短了")
    assert not res_short.passed
    assert "too short" in res_short.reason

    res_ok = pf.evaluate(title="动态波动率择时框架实证", markdown_text="量化研究正文内容" * 20)
    assert res_ok.passed


def test_html_to_markdown_strips_noise_and_truncates() -> None:
    html = """
    <div>
      <h1>标题一</h1>
      <script>alert(1)</script>
      <p>第一段<strong>加粗</strong>内容。</p>
      <div id="js_pc_qr_code">扫码关注</div>
    </div>
    """
    md = html_to_markdown(html)
    assert "# 标题一" in md
    assert "**加粗**" in md
    assert "alert(1)" not in md
    assert "扫码关注" not in md

    truncated = html_to_markdown("<p>" + "A" * 200 + "</p>", max_chars=50)
    assert "[...文章已截断...]" in truncated


def test_inline_wechat_images_compresses_to_base64() -> None:
    # Build a 1400x400 RGBA PNG in memory to test resizing + RGBA->JPEG conversion
    img = Image.new("RGBA", (1400, 400), (20, 120, 220, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("referer") == "https://mp.weixin.qq.com/"
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})

    transport = httpx.MockTransport(_handler)
    raw_html = '<p>Chart:</p><img data-src="https://mmbiz.qpic.cn/demo/640" loading="lazy" />'

    async def _run() -> str:
        async with httpx.AsyncClient(transport=transport) as client:
            return await inline_wechat_images_async(raw_html, max_width=800, http_client=client)

    inlined = asyncio.run(_run())
    assert 'src="data:image/jpeg;base64,' in inlined
    assert "data-src=" not in inlined
    assert 'loading="lazy"' not in inlined


def test_strip_hidden_wechat_inline_styles_and_dynamic_verdict_badge() -> None:
    img = Image.new("RGB", (100, 100), (10, 100, 200))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})

    raw_html = (
        '<div id="js_content" class="rich_media_content" style="visibility: hidden; opacity: 0; ">'
        '<p style="visibility: hidden; opacity: 0; color: #333;">正文段落</p>'
        '<p style="display: none;">追踪隐藏节点</p>'
        '<img data-src="https://mmbiz.qpic.cn/demo/640" '
        'style="visibility: hidden; opacity: 0; height: 0px; width: 676px;" />'
        "</div>"
    )

    async def _run() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
            return await inline_wechat_images_async(raw_html, http_client=client)

    inlined = asyncio.run(_run())
    assert "visibility: hidden" not in inlined
    assert "opacity: 0" not in inlined
    assert "height: 0px" not in inlined
    assert "color: #333" in inlined
    assert "width: 676px" in inlined
    assert "display: none" in inlined
    assert 'src="data:image/jpeg;base64,' in inlined
    assert "data-src=" not in inlined

    article = Article(
        article_id="art-vis-1",
        source_name="test-source",
        source_type=SourceType.WECHAT,
        title="测试标题",
        url="https://mp.weixin.qq.com/s/test",
        canonical_url="https://mp.weixin.qq.com/s/test",
    )
    screen_res = ScreenResult(
        verdict=ScreenVerdict.REJECT,
        score=20,
        category="噪声过滤",
        one_line_summary="摘要",
        reason="理由",
    )
    printable = build_printable_html(article, screen_res, inlined)
    assert "visibility: visible !important;" in printable
    assert "opacity: 1 !important;" in printable
    assert "REJECT · 20分 · 噪声过滤" in printable
    assert "PASS · 20分" not in printable


def test_inline_images_uses_domain_scoped_headers() -> None:
    img = Image.new("RGB", (60, 60), (40, 140, 200))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    seen_headers: dict[str, tuple[str | None, str | None]] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_headers[str(request.url)] = (
            request.headers.get("referer"),
            request.headers.get("user-agent"),
        )
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})

    raw_html = (
        '<img src="https://mmbiz.qpic.cn/a.png" />'
        '<img src="https://mp.weixin.qq.com/b.png" />'
        '<img src="https://quantpedia.com/wp-content/uploads/c.png" />'
        '<img src="https://alphaarchitect.com/images/d.png" />'
        '<img src="https://bigquant.com/static/e.png" />'
        '<img src="https://evilqpic.cn/f.png" />'
    )

    async def _run() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
            return await inline_wechat_images_async(raw_html, http_client=client)

    inlined = asyncio.run(_run())
    assert inlined.count('src="data:image/jpeg;base64,') == 6

    for wechat_url in (
        "https://mmbiz.qpic.cn/a.png",
        "https://mp.weixin.qq.com/b.png",
    ):
        referer, ua = seen_headers[wechat_url]
        assert referer == "https://mp.weixin.qq.com/"
        assert ua and "Mozilla/5.0" in ua

    for external_url in (
        "https://quantpedia.com/wp-content/uploads/c.png",
        "https://alphaarchitect.com/images/d.png",
        "https://bigquant.com/static/e.png",
        "https://evilqpic.cn/f.png",
    ):
        referer, ua = seen_headers[external_url]
        assert referer is None
        assert ua and "Mozilla/5.0" in ua


def test_build_printable_html_renders_clickable_meta_url_and_body_link_styles() -> None:
    long_url = (
        "https://mp.weixin.qq.com/s?__biz=MzA%3D&mid=2650001&idx=1&sn="
        + "a" * 80
    )
    article = Article(
        article_id="art-link-1",
        source_name="test-source",
        source_type=SourceType.WECHAT,
        title="超链接渲染测试",
        url=long_url,
        canonical_url=long_url,
    )
    screen_res = ScreenResult(
        verdict=ScreenVerdict.PASS,
        score=88,
        category="因子研究",
        one_line_summary="摘要",
        reason="理由",
    )
    body_html = (
        '<p>正文参考：<a href="https://quantpedia.com/strategies/demo/" '
        'style="visibility:hidden;pointer-events:none;">策略原文</a></p>'
    )
    pdf_url = "https://pdf.dfcfw.com/pdf/H3_AP202612260001_1.pdf"

    printable = build_printable_html(article, screen_res, body_html, original_pdf_url=pdf_url)
    esc_long_url = long_url.replace("&", "&amp;")
    expected_meta_link = (
        f'<div class="meta-url">原文链接：<a href="{esc_long_url}">{esc_long_url}</a></div>'
    )
    assert expected_meta_link in printable
    assert f'<div class="meta-url">原版 PDF：<a href="{pdf_url}">{pdf_url}</a></div>' in printable
    assert ".meta-url a {" in printable
    assert "overflow-wrap: anywhere;" in printable
    assert "word-break: break-all;" in printable
    assert ".article-body a {" in printable
    assert "pointer-events: auto !important;" in printable
    assert 'href="https://quantpedia.com/strategies/demo/"' in printable

    # Non-http(s) canonical_url should not be emitted as a clickable href
    unsafe_article = article.model_copy(update={"canonical_url": "javascript:alert(1)"})
    unsafe_html = build_printable_html(unsafe_article, screen_res, body_html)
    assert 'href="javascript:' not in unsafe_html
    assert "原版 PDF：" not in unsafe_html


def test_extract_eastmoney_pdf_url_behavior_and_silent_failure() -> None:
    report_url = "https://data.eastmoney.com/report/zw_strategy.jshtml?encodeUrl=abc"
    expected_pdf = "https://pdf.dfcfw.com/pdf/H3_AP202612260001_1.pdf"
    calls: list[httpx.Request] = []

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        body = (
            '<script>var initdata = {"attachUrl":"https:\\/\\/pdf.dfcfw.com'
            '\\/pdf\\/H3_AP202612260001_1.pdf"};</script>'
        )
        return httpx.Response(200, text=body)

    with httpx.Client(transport=httpx.MockTransport(_ok_handler)) as client:
        # Already present in body -> skip network call
        assert (
            extract_eastmoney_pdf_url(
                report_url,
                f'<a href="{expected_pdf}">PDF</a>',
                http_client=client,
            )
            is None
        )
        assert len(calls) == 0

        # Non-eastmoney URL -> skip network call
        assert (
            extract_eastmoney_pdf_url(
                "https://quantpedia.com/some-article/",
                "<p>body</p>",
                http_client=client,
            )
            is None
        )
        assert len(calls) == 0

        # Eastmoney report URL without PDF in body -> extract using generic UA
        extracted = extract_eastmoney_pdf_url(report_url, "<p>summary</p>", http_client=client)
        assert extracted == expected_pdf
        assert len(calls) == 1
        assert calls[0].headers.get("referer") is None
        assert calls[0].headers.get("user-agent") is not None

    def _fail_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="server error")

    with httpx.Client(transport=httpx.MockTransport(_fail_handler)) as client:
        assert extract_eastmoney_pdf_url(report_url, "<p>summary</p>", http_client=client) is None

    def _boom_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("network down")

    with httpx.Client(transport=httpx.MockTransport(_boom_handler)) as client:
        assert extract_eastmoney_pdf_url(report_url, "<p>summary</p>", http_client=client) is None
