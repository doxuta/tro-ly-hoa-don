"""Hàng đợi công việc: xử lý lần lượt từng hóa đơn (tránh đăng nhập cổng thuế chồng chéo)."""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Optional

log = logging.getLogger(__name__)

Job = Callable[[], Awaitable[None]]
ErrorHandler = Callable[[BaseException], Awaitable[None]]


class JobRunner:
    def __init__(self) -> None:
        self._queue: "asyncio.Queue[tuple[Job, Optional[ErrorHandler]]]" = asyncio.Queue()
        self._busy = False

    @property
    def pending(self) -> int:
        return self._queue.qsize() + (1 if self._busy else 0)

    def submit(self, job: Job, on_error: Optional[ErrorHandler] = None) -> None:
        self._queue.put_nowait((job, on_error))

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                job, on_error = await asyncio.wait_for(self._queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            self._busy = True
            try:
                await job()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("Công việc bị lỗi")
                if on_error is not None:
                    try:
                        await on_error(exc)
                    except Exception:
                        log.exception("Không báo được lỗi")
            finally:
                self._busy = False
                self._queue.task_done()

    async def drain(self) -> None:
        """Chờ hết việc (dùng trong test)."""
        await self._queue.join()
