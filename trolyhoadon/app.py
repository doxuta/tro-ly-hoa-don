"""Ghép các phần lại và chạy: bot Telegram + theo dõi thư mục + hàng đợi xử lý."""

from __future__ import annotations

import asyncio
import logging
import os
import random
import socket
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from .beec import BeecUploader
from .config import Config, get_secret
from .desktop_ui import DesktopAsker, DesktopUI
from .gdt import DEFAULT_UA, GdtClient
from .jobs import JobRunner
from .pipeline import CaptchaAsker, Pipeline
from .store import Store
from .vision import VisionExtractor
from .watcher import FolderWatcher, move_processed

log = logging.getLogger("trolyhoadon")


def setup_logging(cfg: Config, verbose: bool = False) -> None:
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = RotatingFileHandler(cfg.log_dir / "trolyhoadon.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
    root.addHandler(ch)
    for noisy in ("httpx", "httpcore", "telegram", "apscheduler"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def build_pipeline(cfg: Config) -> tuple[Pipeline, Store, Optional[BeecUploader]]:
    store = Store(cfg.db_path)
    gdt = GdtClient(
        cfg.tax_code,
        lambda: get_secret("gdt_password"),
        store,
        min_delay=cfg.gdt_min_delay,
        verify_tls=cfg.gdt_verify_tls,
        user_agent=cfg.gdt_user_agent or DEFAULT_UA,
    )
    vision = VisionExtractor(get_secret("anthropic_api_key"), cfg.vision_model)
    beec = None
    if cfg.beec.enabled:
        beec = BeecUploader(
            cfg.beec, cfg.data_dir, lambda: get_secret("beec_username"), lambda: get_secret("beec_password")
        )
    return Pipeline(cfg, store, gdt, vision, beec), store, beec


def _append_journal(cfg: Config, line: str) -> None:
    try:
        with open(cfg.root_dir / "Nhật ký xử lý.txt", "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%d/%m/%Y %H:%M}  {line}\n")
    except OSError:
        pass


async def run_app(cfg: Config) -> None:
    cfg.ensure_dirs()
    if not cfg.tax_code:
        log.warning("Chưa cài MST hộ kinh doanh trong config.toml — chạy thiet-lap.bat trước.")

    pipeline, store, beec = build_pipeline(cfg)
    jobs = JobRunner()
    stop = asyncio.Event()

    desktop = DesktopUI.try_start() if cfg.desktop_popups else None

    telegram = None
    token = get_secret("telegram_token")
    if cfg.telegram_enabled and token:
        from .telegram_bot import TelegramFront

        telegram = TelegramFront(token, cfg, store, pipeline, jobs)
        if not telegram.allowed_ids():
            code = store.get_meta("pair_code")  # có thể do bộ cài đặt sẵn
            if not code:
                code = f"{random.SystemRandom().randint(0, 999999):06d}"
                store.set_meta("pair_code", code)
            log.info("=" * 60)
            log.info("MÃ GHÉP ĐÔI TELEGRAM: %s", code)
            log.info("Trên điện thoại, mở bot và gõ:  /start %s", code)
            log.info("=" * 60)
    elif cfg.telegram_enabled:
        log.warning("Chưa có token bot Telegram — chỉ dùng được thư mục trên máy. Chạy thiet-lap.bat để thêm.")

    def folder_asker() -> Optional[CaptchaAsker]:
        if desktop is not None:
            return DesktopAsker(desktop)
        if telegram is not None and telegram.allowed_ids():
            return telegram.asker_for_admins()
        return None

    watcher: Optional[FolderWatcher] = None

    def submit_file(path: Path) -> None:
        async def job() -> None:
            try:
                data = path.read_bytes()
                result = await pipeline.process(data, path.name, "thu-muc", folder_asker())
                target = cfg.done_dir if result.ok else cfg.error_dir
                move_processed(path, target)
                _append_journal(cfg, f"{path.name}: {result.text().splitlines()[0]}")
                log.info("%s -> %s", path.name, result.title)
                if desktop is not None and (not result.ok or result.warnings):
                    desktop.notify("Trợ lý hóa đơn", f"{path.name}\n\n{result.text()}")
                if telegram is not None:
                    await telegram.notify_admins(f"🖥️ Từ máy tính: {path.name}\n{result.text()}")
            finally:
                if watcher is not None:
                    watcher.release(path)

        async def on_error(exc: BaseException) -> None:
            try:
                move_processed(path, cfg.error_dir)
            except OSError:
                pass
            _append_journal(cfg, f"{path.name}: LỖI {exc}")
            if desktop is not None:
                desktop.notify("Trợ lý hóa đơn – lỗi", f"{path.name}\n\n{exc}")

        jobs.submit(job, on_error)

    tasks = [asyncio.create_task(jobs.run(stop), name="jobs")]
    if cfg.watch_folder:
        watcher = FolderWatcher(cfg.inbox_dir, submit_file)
        tasks.append(asyncio.create_task(watcher.run(stop), name="watcher"))

    if telegram is not None:

        async def start_telegram() -> None:
            delay = 30
            while not stop.is_set():
                try:
                    await telegram.start()
                    await announce_install()
                    return
                except Exception as exc:  # mất mạng lúc mở máy...: thư mục vẫn chạy, bot thử lại sau
                    log.warning("Chưa kết nối được Telegram (%s). Thử lại sau %d giây.", exc, delay)
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=delay)
                    except asyncio.TimeoutError:
                        pass
                    delay = min(delay * 2, 600)

        async def announce_install() -> None:
            """Lần chạy đầu tiên sau khi cài: báo về điện thoại để biết máy nhà thuốc đã sẵn sàng."""
            if store.get_meta("da_bao_cai_xong") or not telegram.allowed_ids():
                return
            from .telegram_bot import setup_missing

            missing = setup_missing(cfg, pipeline)
            text = f"✅ Trợ lý hóa đơn đã cài xong và đang chạy trên máy tính nhà thuốc ({socket.gethostname()})."
            if missing:
                text += "\nCòn thiếu:\n" + "\n".join(f"• {m}" for m in missing)
            else:
                text += "\nGửi thử 1 hóa đơn PDF nhé."
            await telegram.notify_admins(text)
            store.set_meta("da_bao_cai_xong", "1")

        tasks.append(asyncio.create_task(start_telegram(), name="telegram"))

    log.info("Trợ lý hóa đơn đang chạy. Thả PDF/ảnh/XML vào: %s", cfg.inbox_dir)
    log.info("File XML lấy được nằm ở: %s", cfg.output_dir)
    log.info("Đóng cửa sổ này (hoặc Ctrl+C) để tắt.")
    try:
        await stop.wait()
    finally:
        stop.set()
        if telegram is not None:
            await telegram.stop()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if beec is not None:
            await beec.close()
        await pipeline.gdt.aclose()
        store.close()


def open_file(path: Path) -> None:
    try:
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            os.system(f'open "{path}"')
    except Exception:
        pass
