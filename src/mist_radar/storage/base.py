"""Abstract storage backend contract."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path


class StorageBackend(ABC):
    """Contract for storing a rendered PDF under a date-partitioned inbox."""

    @abstractmethod
    def upload(self, local_pdf: Path, date_str: str, filename: str) -> str:
        """Store `local_pdf` under `<root>/<date_str>/<filename>` and return a reference/URL."""
