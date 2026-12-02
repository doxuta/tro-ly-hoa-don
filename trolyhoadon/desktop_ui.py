"""Cửa sổ nhỏ trên máy tính: hỏi captcha và báo kết quả (dùng Tkinter có sẵn trong Python).

Toàn bộ Tkinter chạy trong MỘT luồng riêng; các phần khác gửi yêu cầu qua hàng đợi.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures as cf
import logging
import queue
import threading
from typing import Callable, Optional

log = logging.getLogger(__name__)

FONT = ("Segoe UI", 11)


def _bmp_only(text: str) -> str:
    """Tk trên Windows không vẽ được emoji ngoài dải U+FFFF -> bỏ đi."""
    return "".join(ch for ch in text if ord(ch) <= 0xFFFF)


def _center(top) -> None:
    top.update_idletasks()
    w, h = top.winfo_width(), top.winfo_height()
    x = max(0, (top.winfo_screenwidth() - w) // 2)
    y = max(0, (top.winfo_screenheight() - h) // 3)
    top.geometry(f"+{x}+{y}")


class DesktopUI:
    def __init__(self) -> None:
        self._q: "queue.Queue[Callable[[], None]]" = queue.Queue()
        self._ready = threading.Event()
        self.ok = False
        self.root = None
        self._thread = threading.Thread(target=self._run, name="desktop-ui", daemon=True)

    @classmethod
    def try_start(cls) -> Optional["DesktopUI"]:
        try:
            import tkinter  # noqa: F401
        except Exception:
            return None
        ui = cls()
        ui._thread.start()
        ui._ready.wait(10)
        return ui if ui.ok else None

    def _run(self) -> None:
        try:
            import tkinter as tk

            self.root = tk.Tk()
            self.root.withdraw()
            self.ok = True
        except Exception:
            log.info("Không mở được giao diện cửa sổ (Tkinter)", exc_info=True)
            self._ready.set()
            return
        self._ready.set()
        self.root.after(150, self._poll)
        self.root.mainloop()

    def _poll(self) -> None:
        try:
            while True:
                fn = self._q.get_nowait()
                try:
                    fn()
                except Exception:
                    log.exception("Lỗi giao diện")
        except queue.Empty:
            pass
        self.root.after(150, self._poll)

    # ---------------- captcha

    def ask_captcha(self, png: Optional[bytes], attempt: int) -> "cf.Future[Optional[str]]":
        fut: "cf.Future[Optional[str]]" = cf.Future()
        self._q.put(lambda: self._show_captcha(png, attempt, fut))
        return fut

    def _show_captcha(self, png: Optional[bytes], attempt: int, fut: cf.Future) -> None:
        import tkinter as tk

        top = tk.Toplevel(self.root)
        top.title("Trợ lý hóa đơn – cần mã captcha cổng thuế")
        top.attributes("-topmost", True)
        top.resizable(False, False)

        def done(value: Optional[str]) -> None:
            if not fut.done():
                fut.set_result(value)
            top.destroy()

        msg = "Gõ các ký tự trong hình để lấy hóa đơn từ cổng thuế:"
        if attempt > 1:
            msg = "Mã vừa rồi chưa đúng. Gõ lại mã mới trong hình:"
        tk.Label(top, text=msg, font=FONT).pack(padx=18, pady=(16, 8))
        if png:
            img = tk.PhotoImage(data=base64.b64encode(png).decode())
            top._img = img  # giữ tham chiếu để ảnh không bị xóa
            tk.Label(top, image=img, bd=1, relief="solid").pack(padx=18)
        else:
            tk.Label(top, text="(Không vẽ được ảnh captcha)", font=FONT, fg="red").pack(padx=18)
        var = tk.StringVar()
        entry = tk.Entry(top, textvariable=var, font=("Segoe UI", 20), justify="center", width=10)
        entry.pack(pady=10)
        buttons = tk.Frame(top)
        buttons.pack(pady=(0, 16))
        tk.Button(buttons, text="Xong", width=10, font=FONT, command=lambda: done(var.get())).pack(side="left", padx=6)
        tk.Button(buttons, text="Đổi mã khác", font=FONT, command=lambda: done("")).pack(side="left", padx=6)
        tk.Button(buttons, text="Để sau", font=FONT, command=lambda: done(None)).pack(side="left", padx=6)
        entry.bind("<Return>", lambda _e: done(var.get()))
        top.protocol("WM_DELETE_WINDOW", lambda: done(None))
        _center(top)
        top.lift()
        top.after(200, entry.focus_force)

    # ---------------- thông báo

    def notify(self, title: str, text: str) -> None:
        self._q.put(lambda: self._show_message(title, text))

    def _show_message(self, title: str, text: str) -> None:
        import tkinter as tk

        top = tk.Toplevel(self.root)
        top.title(title)
        top.attributes("-topmost", True)
        top.title(_bmp_only(title))
        tk.Label(top, text=_bmp_only(text), font=FONT, justify="left", wraplength=520).pack(padx=18, pady=(16, 10))
        tk.Button(top, text="Đóng", width=10, font=FONT, command=top.destroy).pack(pady=(0, 14))
        top.after(10 * 60 * 1000, lambda: top.winfo_exists() and top.destroy())
        _center(top)
        top.lift()


class DesktopAsker:
    """Hỏi captcha bằng cửa sổ trên máy tính."""

    def __init__(self, ui: DesktopUI, timeout: float = 15 * 60):
        self.ui = ui
        self.timeout = timeout

    async def ask(self, png: Optional[bytes], svg: str, attempt: int) -> Optional[str]:
        fut = self.ui.ask_captcha(png, attempt)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(fut), self.timeout)
        except asyncio.TimeoutError:
            return None
