"""Theo dõi thư mục "1. Thả hóa đơn vào đây" trên Desktop: có file mới là tự xử lý."""

from __future__ import annotations

import asyncio
import logging
import shutil
from datetime import datetime
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

SKIP_SUFFIXES = {".tmp", ".crdownload", ".part", ".partial", ".ini", ".lnk", ".db", ".download"}
ACCEPT_SUFFIXES = {".pdf", ".xml", ".zip", ".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".bmp", ".tif", ".tiff"}


class FolderWatcher:
    def __init__(self, inbox: Path, submit: Callable[[Path], None], interval: float = 3.0):
        self.inbox = inbox
        self.submit = submit
        self.interval = interval
        self._sizes: dict[Path, int] = {}
        self._queued: set[Path] = set()

    def release(self, path: Path) -> None:
        self._queued.discard(path)
        self._sizes.pop(path, None)

    def scan_once(self) -> list[Path]:
        """Trả các file mới đã "đứng yên" (không còn đang chép) để xử lý."""
        ready = []
        if not self.inbox.exists():
            return ready
        current = set()
        for p in self.inbox.iterdir():
            if not p.is_file():
                continue
            name = p.name
            if name.startswith(("~$", ".")) or p.suffix.lower() in SKIP_SUFFIXES:
                continue
            if p.suffix.lower() not in ACCEPT_SUFFIXES:
                continue
            current.add(p)
            if p in self._queued:
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            if size == 0 or self._sizes.get(p) != size:
                self._sizes[p] = size  # chờ thêm 1 vòng để chắc file đã chép xong
                continue
            self._queued.add(p)
            ready.append(p)
        for gone in set(self._sizes) - current:
            self._sizes.pop(gone, None)
        return ready

    async def run(self, stop: asyncio.Event) -> None:
        log.info("Đang theo dõi thư mục: %s", self.inbox)
        while not stop.is_set():
            try:
                for p in self.scan_once():
                    self.submit(p)
            except Exception:
                log.exception("Lỗi khi quét thư mục")
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass


def move_processed(path: Path, target_dir: Path) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / f"{datetime.now():%Y%m%d-%H%M%S} {path.name}"
    shutil.move(str(path), str(dest))
    return dest
