"""Reserved v2 adapter placeholders for generic web pages and native PDF feeds."""

from __future__ import annotations

from datetime import datetime

from mist_radar.adapters.base import SourceAdapter
from mist_radar.config import FeedConfig
from mist_radar.models import Article


class GenericWebAdapter(SourceAdapter):
    """Reserved v2 slot for arbitrary web blog / RSS / Atom feeds."""

    def fetch(self, feed: FeedConfig, since: datetime | None = None) -> list[Article]:
        raise NotImplementedError(
            f"generic_web adapter is reserved for v2 and not implemented yet (feed={feed.name})."
        )


class NativePdfAdapter(SourceAdapter):
    """Reserved v2 slot for direct PDF research reports (arXiv, SSRN, sell-side)."""

    def fetch(self, feed: FeedConfig, since: datetime | None = None) -> list[Article]:
        raise NotImplementedError(
            f"native_pdf adapter is reserved for v2 and not implemented yet (feed={feed.name})."
        )
