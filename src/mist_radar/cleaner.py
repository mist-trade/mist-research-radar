"""HTML-to-Markdown cleaner (for LLM screening) and WeChat image base64 inliner (for PDF)."""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
from collections.abc import Iterable
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup
from bs4.element import NavigableString, PageElement, Tag
from PIL import Image

logger = logging.getLogger(__name__)

_NOISE_TAGS = ("script", "style", "noscript", "iframe", "svg")
_NOISE_IDS_OR_CLASSES = (
    "js_pc_qr_code",
    "qr_code_pc",
    "qr_code_pc_outer",
    "rich_media_tool",
    "js_toobar3",
)
_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_WECHAT_HEADERS = {
    "Referer": "https://mp.weixin.qq.com/",
    "User-Agent": _DEFAULT_USER_AGENT,
}
_GENERIC_IMAGE_HEADERS = {
    "User-Agent": _DEFAULT_USER_AGENT,
}
_WECHAT_IMAGE_DOMAINS = ("qpic.cn", "weixin.qq.com")


def _select_image_headers(url: str) -> dict[str, str]:
    """Use WeChat Referer headers only for qpic.cn / weixin.qq.com hosts."""
    hostname = (urlsplit(url).hostname or "").lower().rstrip(".")
    if any(
        hostname == domain or hostname.endswith(f".{domain}")
        for domain in _WECHAT_IMAGE_DOMAINS
    ):
        return _WECHAT_HEADERS
    return _GENERIC_IMAGE_HEADERS


def _strip_noise(soup: BeautifulSoup) -> None:
    for tag_name in _NOISE_TAGS:
        for node in soup.find_all(tag_name):
            node.decompose()

    for selector in _NOISE_IDS_OR_CLASSES:
        for node in soup.find_all(id=selector):
            node.decompose()
        for node in soup.find_all(class_=selector):
            node.decompose()


_ZERO_VALUE_RE = re.compile(r"^0+(?:\.0+)?(?:px|%|em|rem|pt)?$", re.IGNORECASE)


def _filter_inline_style(
    style_text: str,
    *,
    strip_visibility: bool = True,
    strip_zero_opacity: bool = True,
    strip_zero_height: bool = False,
) -> str:
    kept: list[str] = []
    for raw_decl in style_text.split(";"):
        decl = raw_decl.strip()
        if not decl or ":" not in decl:
            continue
        prop, val = decl.split(":", 1)
        prop_l = prop.strip().lower()
        val_l = val.strip().lower().replace("!important", "").strip()

        if strip_visibility and prop_l == "visibility" and val_l in {"hidden", "collapse"}:
            continue
        if strip_zero_opacity and prop_l == "opacity" and _ZERO_VALUE_RE.match(val_l):
            continue
        if strip_zero_height and prop_l == "height" and _ZERO_VALUE_RE.match(val_l):
            continue
        kept.append(decl)
    return "; ".join(kept)


def _strip_hidden_inline_styles(soup: BeautifulSoup) -> None:
    """Remove WeChat visibility:hidden / opacity:0 styles while preserving display:none."""
    for tag in soup.find_all(style=True):
        if not isinstance(tag, Tag):
            continue
        style_attr = tag.get("style")
        if not isinstance(style_attr, str) or not style_attr.strip():
            continue
        cleaned = _filter_inline_style(
            style_attr,
            strip_visibility=True,
            strip_zero_opacity=True,
            strip_zero_height=(tag.name.lower() == "img"),
        )
        if cleaned:
            tag["style"] = cleaned
        elif "style" in tag.attrs:
            del tag.attrs["style"]


def _sanitize_img_inline_style(tag: Tag) -> None:
    """Ensure inlined images cannot stay invisible or collapsed due to inline style."""
    style_attr = tag.get("style")
    if not isinstance(style_attr, str) or not style_attr.strip():
        return
    cleaned = _filter_inline_style(
        style_attr,
        strip_visibility=True,
        strip_zero_opacity=True,
        strip_zero_height=True,
    )
    if cleaned:
        tag["style"] = cleaned
    elif "style" in tag.attrs:
        del tag.attrs["style"]


def _render_node_to_md(node: PageElement) -> str:
    if isinstance(node, NavigableString):
        return str(node)
    if not isinstance(node, Tag):
        return ""

    name = node.name.lower() if node.name else ""
    if name in _NOISE_TAGS:
        return ""
    if name == "br":
        return "\n"
    if name == "hr":
        return "\n---\n"
    if name == "img":
        alt_attr = node.get("alt")
        alt = alt_attr.strip() if isinstance(alt_attr, str) else ""
        return f"[图片: {alt}]" if alt else ""

    children_text = "".join(_render_node_to_md(child) for child in node.children)
    stripped = children_text.strip()
    if not stripped:
        return ""

    if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        level = int(name[1])
        return f"\n\n{'#' * level} {stripped}\n\n"
    if name == "p":
        return f"\n\n{stripped}\n\n"
    if name == "li":
        return f"\n- {stripped}"
    if name == "blockquote":
        quoted = "\n".join(f"> {line}" for line in stripped.splitlines() if line.strip())
        return f"\n\n{quoted}\n\n"
    if name == "pre":
        return f"\n\n```\n{stripped}\n```\n\n"
    if name == "code":
        return f"`{stripped}`"
    if name in {"strong", "b"}:
        return f"**{stripped}**"
    if name == "tr":
        cells = [
            cell.get_text(" ", strip=True)
            for cell in node.find_all(["th", "td"], recursive=False)
        ]
        if cells:
            return "\n| " + " | ".join(cells) + " |"
        return f"\n{stripped}"
    if name in {"div", "section", "article", "ul", "ol", "table", "thead", "tbody"}:
        return f"\n{stripped}\n"

    return children_text


def html_to_markdown(html: str, *, max_chars: int | None = None) -> str:
    """Convert raw article HTML into clean plain-text Markdown for LLM screening."""
    if not html or not html.strip():
        return ""

    soup = BeautifulSoup(html, "html.parser")
    _strip_noise(soup)

    root: Tag | BeautifulSoup = soup.body if soup.body is not None else soup
    raw_md = "".join(_render_node_to_md(child) for child in root.children)
    # Normalize whitespace while preserving paragraph breaks
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw_md.splitlines()]
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    if max_chars is not None and len(cleaned) > max_chars:
        return cleaned[:max_chars].rstrip() + "\n\n[...文章已截断...]"
    return cleaned


def _compress_image_to_data_uri(
    raw_bytes: bytes,
    *,
    max_width: int = 1080,
    jpeg_quality: int = 75,
) -> str:
    """Compress an image byte payload into a JPEG base64 data URI."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        if img.width > max_width:
            ratio = max_width / float(img.width)
            new_height = max(1, int(img.height * ratio))
            img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)

        if img.mode in ("RGBA", "LA", "P"):
            background = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[-1])
            rgb_img = background
        elif img.mode != "RGB":
            rgb_img = img.convert("RGB")
        else:
            rgb_img = img

        buf = io.BytesIO()
        rgb_img.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
        encoded = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{encoded}"


def _extract_img_url(img_tag: Tag) -> str:
    for attr in ("data-src", "src"):
        val = img_tag.get(attr)
        if isinstance(val, str) and val.strip():
            url = val.strip()
            if url.startswith("//"):
                return "https:" + url
            return url
    return ""


async def inline_wechat_images_async(
    html: str,
    *,
    max_width: int = 1080,
    jpeg_quality: int = 75,
    max_concurrency: int = 6,
    timeout: float = 15.0,
    http_client: httpx.AsyncClient | None = None,
) -> str:
    """Concurrently download, compress, and base64-inline WeChat images for offline PDF render."""
    if not html or not html.strip():
        return html

    soup = BeautifulSoup(html, "html.parser")
    _strip_noise(soup)
    _strip_hidden_inline_styles(soup)

    img_tags: list[Tag] = list(soup.find_all("img"))
    if not img_tags:
        return str(soup)

    url_to_tags: dict[str, list[Tag]] = {}
    for tag in img_tags:
        url = _extract_img_url(tag)
        if not url or url.startswith("data:"):
            continue
        if not url.startswith(("http://", "https://")):
            continue
        url_to_tags.setdefault(url, []).append(tag)

    if not url_to_tags:
        return str(soup)

    semaphore = asyncio.Semaphore(max(1, max_concurrency))

    async def _fetch_one(client: httpx.AsyncClient, url: str) -> tuple[str, str | None]:
        async with semaphore:
            try:
                headers = _select_image_headers(url)
                resp = await client.get(url, headers=headers, timeout=timeout)
                resp.raise_for_status()
                data_uri = _compress_image_to_data_uri(
                    resp.content,
                    max_width=max_width,
                    jpeg_quality=jpeg_quality,
                )
                return url, data_uri
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to inline image %s: %s", url, exc)
                return url, None

    async def _run(client: httpx.AsyncClient, urls: Iterable[str]) -> list[tuple[str, str | None]]:
        return await asyncio.gather(*(_fetch_one(client, u) for u in urls))

    if http_client is not None:
        results = await _run(http_client, url_to_tags.keys())
    else:
        async with httpx.AsyncClient(follow_redirects=True, timeout=timeout) as client:
            results = await _run(client, url_to_tags.keys())

    for url, data_uri in results:
        if data_uri is None:
            continue
        for tag in url_to_tags[url]:
            tag["src"] = data_uri
            _sanitize_img_inline_style(tag)
            for lazy_attr in ("data-src", "data-original", "loading"):
                if lazy_attr in tag.attrs:
                    del tag.attrs[lazy_attr]

    return str(soup)


def inline_wechat_images(
    html: str,
    *,
    max_width: int = 1080,
    jpeg_quality: int = 75,
    max_concurrency: int = 6,
    timeout: float = 15.0,
) -> str:
    """Synchronous wrapper around `inline_wechat_images_async`."""
    return asyncio.run(
        inline_wechat_images_async(
            html,
            max_width=max_width,
            jpeg_quality=jpeg_quality,
            max_concurrency=max_concurrency,
            timeout=timeout,
        )
    )
