"""WeChat RSS/Atom adapter targeting local we-mp-rss with canonical URL deduplication."""

from __future__ import annotations

import calendar
import hashlib
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import feedparser
import httpx

from mist_radar.adapters.base import SourceAdapter
from mist_radar.config import FeedConfig
from mist_radar.models import Article, SourceType

_WECHAT_CANONICAL_PARAMS = ("__biz", "mid", "idx", "sn")


def normalize_wechat_url(url: str) -> str:
    """Normalize WeChat article URLs to a stable canonical form for deduplication.

    Examples:
        - Long form:  http://mp.weixin.qq.com/s?__biz=MzA=&mid=1&idx=1&sn=abc&chksm=xyz#rd
                   -> https://mp.weixin.qq.com/s?__biz=MzA=&mid=1&idx=1&sn=abc
        - Short form: http://mp.weixin.qq.com/s/AbCdEf123?scene=21#wechat_redirect
                   -> https://mp.weixin.qq.com/s/AbCdEf123
    """
    raw = url.strip()
    if not raw:
        return ""

    parts = urlsplit(raw)
    host = parts.netloc.lower()
    path = parts.path.rstrip("/") or "/"

    if host == "mp.weixin.qq.com":
        # Short URL: /s/<token>
        if path.startswith("/s/") and len(path) > 3:
            return urlunsplit(("https", host, path, "", ""))
        # Long URL: /s?__biz=...&mid=...&idx=...&sn=...
        if path == "/s":
            query_map = dict(parse_qsl(parts.query, keep_blank_values=True))
            kept = [
                (k, query_map[k]) for k in _WECHAT_CANONICAL_PARAMS if k in query_map
            ]
            if kept:
                return urlunsplit(("https", host, path, urlencode(kept), ""))
            return urlunsplit(("https", host, path, "", ""))

    # Generic fallback: strip utm_* tracking params and fragment
    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_")
    ]
    scheme = parts.scheme.lower() or "https"
    return urlunsplit((scheme, host, path, urlencode(sorted(filtered_query)), ""))


def build_article_id(canonical_url: str, fallback_key: str = "") -> str:
    """Create a deterministic 16-char hex article ID from canonical URL."""
    key = canonical_url.strip() or fallback_key.strip()
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _extract_published_at(entry: Any) -> datetime | None:
    for attr in ("published_parsed", "updated_parsed"):
        parsed = entry.get(attr)
        if parsed is not None:
            timestamp = calendar.timegm(parsed)
            return datetime.fromtimestamp(timestamp, tz=UTC)
    return None


def _extract_raw_html(entry: Any) -> str:
    content_list = entry.get("content")
    if isinstance(content_list, list) and content_list:
        first = content_list[0]
        if isinstance(first, dict) and first.get("value"):
            return str(first["value"])
    summary_detail = entry.get("summary_detail")
    if isinstance(summary_detail, dict) and summary_detail.get("value"):
        return str(summary_detail["value"])
    return str(entry.get("summary") or "")


class WeChatRssAdapter(SourceAdapter):
    """Fetches and normalizes articles from a we-mp-rss RSS/Atom endpoint."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 30.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/") + "/"
        self.timeout = timeout
        self._http_client = http_client

    def resolve_feed_url(self, feed_url: str) -> str:
        if feed_url.startswith(("http://", "https://")):
            return feed_url
        return urljoin(self.base_url, feed_url.lstrip("/"))

    def parse_xml(
        self,
        xml_text: str,
        feed: FeedConfig,
        since: datetime | None = None,
    ) -> list[Article]:
        parsed = feedparser.parse(xml_text)
        articles: list[Article] = []
        seen_canonical: set[str] = set()

        for entry in parsed.entries:
            title = str(entry.get("title") or "").strip()
            link = str(entry.get("link") or "").strip()
            guid = str(entry.get("id") or entry.get("guid") or "").strip()
            canonical = normalize_wechat_url(link) if link else guid
            if not canonical or canonical in seen_canonical:
                continue

            published_at = _extract_published_at(entry)
            if since is not None and published_at is not None and published_at < since:
                continue

            seen_canonical.add(canonical)
            raw_html = _extract_raw_html(entry)
            summary = str(entry.get("summary") or "").strip()
            author = str(entry.get("author") or feed.name).strip()

            articles.append(
                Article(
                    article_id=build_article_id(canonical, fallback_key=f"{feed.name}:{title}"),
                    source_name=feed.name,
                    source_type=SourceType.WECHAT,
                    title=title or "(无标题)",
                    url=link or canonical,
                    canonical_url=canonical,
                    author=author,
                    published_at=published_at,
                    raw_html=raw_html,
                    summary=summary,
                )
            )
        return articles

    def fetch(self, feed: FeedConfig, since: datetime | None = None) -> list[Article]:
        url = self.resolve_feed_url(feed.url)
        if self._http_client is not None:
            response = self._http_client.get(url, timeout=self.timeout)
            response.raise_for_status()
            return self.parse_xml(response.text, feed, since=since)

        with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
            response = client.get(url)
            response.raise_for_status()
            return self.parse_xml(response.text, feed, since=since)
