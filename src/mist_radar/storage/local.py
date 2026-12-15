"""Local directory storage backend for debugging and offline archiving."""

from __future__ import annotations

import shutil
from pathlib import Path

from mist_radar.storage.base import StorageBackend


class LocalDirStorage(StorageBackend):
    """Copies rendered PDFs into `<root_dir>/<YYYY-MM-DD>/<filename>`."""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = root_dir

    def upload(self, local_pdf: Path, date_str: str, filename: str) -> str:
        target_dir = self.root_dir / date_str
        target_dir.mkdir(parents=True, exist_ok=True)
        dest = target_dir / filename
        if local_pdf.resolve() != dest.resolve():
            shutil.copy2(local_pdf, dest)
        return str(dest)
