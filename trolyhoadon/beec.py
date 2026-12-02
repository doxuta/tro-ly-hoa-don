"""Tự động đưa file XML vào phần mềm nhà thuốc BEEC (chạy trên trình duyệt) bằng Playwright.

BEEC không có tài liệu API công khai, nên chương trình "bấm hộ" giống người dùng theo
danh sách bước khai báo trong config.toml ([beec] import_steps). Lần đầu cần ghi lại
các bước trên máy thật bằng lệnh: ghi-buoc-beec.bat (Playwright codegen).

Các hành động hỗ trợ trong mỗi bước:
  goto        url
  click       selector
  fill        selector, value
  upload      selector (thẻ <input type=file>), value (mặc định "{xml}")
  upload_via_chooser  selector (nút mở hộp chọn file), value (mặc định "{xml}")
  press       selector, key
  wait_for    selector [, state = visible|hidden|attached]
  wait_ms     ms
  expect_text value  (chờ dòng chữ xuất hiện, VD "thành công")
  fail_if     selector (nếu thấy phần tử này -> báo lỗi, VD thông báo lỗi của BEEC)
Biến dùng trong url/value: {xml}, {username}, {password}
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from .config import BeecConfig

log = logging.getLogger(__name__)


class BeecStepError(RuntimeError):
    pass


def fill_vars(text: str, variables: dict) -> str:
    for k, v in variables.items():
        text = text.replace("{" + k + "}", v)
    return text


async def run_step(page, step: dict, variables: dict, default_timeout: int) -> None:
    action = str(step.get("action", "")).strip()
    selector = step.get("selector")
    timeout = int(step.get("timeout_ms", default_timeout))
    value = fill_vars(str(step.get("value", "")), variables)

    def loc():
        if not selector:
            raise BeecStepError(f"Bước '{action}' thiếu selector")
        return page.locator(fill_vars(str(selector), variables)).first

    if action == "goto":
        await page.goto(fill_vars(str(step["url"]), variables), timeout=timeout)
    elif action == "click":
        await loc().click(timeout=timeout)
    elif action == "fill":
        await loc().fill(value, timeout=timeout)
    elif action == "upload":
        await loc().set_input_files(value or variables["xml"], timeout=timeout)
    elif action == "upload_via_chooser":
        async with page.expect_file_chooser(timeout=timeout) as info:
            await loc().click(timeout=timeout)
        chooser = await info.value
        await chooser.set_files(value or variables["xml"])
    elif action == "press":
        await loc().press(str(step.get("key", "Enter")), timeout=timeout)
    elif action == "wait_for":
        await loc().wait_for(state=str(step.get("state", "visible")), timeout=timeout)
    elif action == "wait_ms":
        await page.wait_for_timeout(int(step.get("ms", 1000)))
    elif action == "expect_text":
        await page.get_by_text(value).first.wait_for(state="visible", timeout=timeout)
    elif action == "fail_if":
        try:
            await loc().wait_for(state="visible", timeout=int(step.get("timeout_ms", 1500)))
        except Exception:
            return  # không thấy lỗi -> tốt
        text = (await loc().inner_text()).strip()
        raise BeecStepError(f"BEEC báo: {text or selector}")
    else:
        raise BeecStepError(f"Không hiểu bước '{action}'")


class BeecUploader:
    def __init__(
        self,
        cfg: BeecConfig,
        data_dir: Path,
        username: Callable[[], Optional[str]],
        password: Callable[[], Optional[str]],
    ):
        self.cfg = cfg
        self.data_dir = data_dir
        self._username = username
        self._password = password
        self._lock = asyncio.Lock()
        self._pw = None
        self._ctx = None

    async def _ensure_browser(self):
        if self._ctx is not None:
            return
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        profile = self.data_dir / "beec-trinh-duyet"
        profile.mkdir(parents=True, exist_ok=True)
        self._ctx = await self._pw.chromium.launch_persistent_context(
            user_data_dir=str(profile),
            channel=self.cfg.browser_channel or None,
            headless=self.cfg.headless,
            viewport={"width": 1366, "height": 850},
        )

    async def close(self) -> None:
        try:
            if self._ctx is not None:
                await self._ctx.close()
            if self._pw is not None:
                await self._pw.stop()
        finally:
            self._ctx = None
            self._pw = None

    async def import_xml(self, xml_path: Path) -> tuple[bool, str]:
        if not self.cfg.import_steps:
            return False, "chưa khai báo các bước nhập XML trong config.toml (mục [beec])."
        async with self._lock:
            try:
                await self._ensure_browser()
            except Exception as exc:
                return False, f"không mở được trình duyệt Chrome: {exc}"
            page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
            variables = {
                "xml": str(xml_path),
                "username": self._username() or "",
                "password": self._password() or "",
            }
            try:
                if self.cfg.start_url:
                    await page.goto(self.cfg.start_url, timeout=self.cfg.timeout_ms)
                if self.cfg.login_steps and self.cfg.logged_in_selector:
                    try:
                        await page.locator(self.cfg.logged_in_selector).first.wait_for(state="visible", timeout=6000)
                    except Exception:
                        log.info("BEEC chưa đăng nhập, chạy các bước đăng nhập")
                        for step in self.cfg.login_steps:
                            await run_step(page, step, variables, self.cfg.timeout_ms)
                for step in self.cfg.import_steps:
                    await run_step(page, step, variables, self.cfg.timeout_ms)
                return True, "ok"
            except Exception as exc:
                shots = self.data_dir / "beec-loi"
                shots.mkdir(parents=True, exist_ok=True)
                shot = shots / f"{datetime.now():%Y%m%d-%H%M%S}.png"
                try:
                    await page.screenshot(path=str(shot), full_page=True)
                    where = f" (ảnh màn hình: {shot})"
                except Exception:
                    where = ""
                log.warning("Nhập BEEC lỗi: %s", exc)
                return False, f"{exc}{where}"
