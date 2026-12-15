"""Abstract base class for content source adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from mist_radar.config import FeedConfig
from mist_radar.models import Article


class SourceAdapter(ABC):
    """Contract for fetching normalized articles from an external source."""

    @abstractmethod
    def fetch(self, feed: FeedConfig, since: datetime | None = None) -> list[Article]:
        """Fetch articles from a configured feed, optionally filtered by `since`."""
