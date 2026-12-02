"""Thử bộ "bấm hộ" BEEC trên một trang BEEC GIẢ LẬP (cần Chrome + Playwright; không có thì bỏ qua)."""

import functools
import http.server
import shutil
import threading
from pathlib import Path

import pytest

from trolyhoadon.beec import BeecUploader
from trolyhoadon.config import BeecConfig

from .helpers import make_invoice_xml

FAKE_SITE = Path(__file__).resolve().parent / "fixtures" / "beec_fake"


def _chrome_available() -> bool:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False
    return bool(shutil.which("google-chrome") or shutil.which("chrome") or shutil.which("google-chrome-stable"))


pytestmark = pytest.mark.skipif(not _chrome_available(), reason="cần Playwright + Google Chrome")


@pytest.fixture
def site():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(FAKE_SITE))
    handler.log_message = lambda *a, **k: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
    server.shutdown()


def beec_config(url: str) -> BeecConfig:
    return BeecConfig(
        enabled=True,
        start_url=url,
        browser_channel="chrome",
        headless=True,
        timeout_ms=8000,
        logged_in_selector="text=Hệ thống",
        login_steps=[
            {"action": "fill", "selector": "input[name=username]", "value": "{username}"},
            {"action": "fill", "selector": "input[type=password]", "value": "{password}"},
            {"action": "click", "selector": "button:has-text('Đăng nhập')"},
            {"action": "wait_for", "selector": "text=Hệ thống"},
        ],
        import_steps=[
            {"action": "click", "selector": "text=Nhập từ XML"},
            {"action": "upload", "selector": "input[type=file]"},
            {"action": "click", "selector": "button:has-text('Lưu')"},
            {"action": "fail_if", "selector": ".toast-error"},
            {"action": "expect_text", "value": "thành công"},
        ],
    )


@pytest.mark.asyncio
async def test_login_then_import_and_error_screenshot(site, tmp_path):
    xml_path = tmp_path / "2026-11-30 - DƯỢC PHẨM MẪU - 1C26TAA - 00000123.xml"
    xml_path.write_bytes(make_invoice_xml())
    up = BeecUploader(beec_config(site), tmp_path, lambda: "me", lambda: "mk-beec")
    try:
        ok, note = await up.import_xml(xml_path)
        assert ok, note
        page = up._ctx.pages[0]
        assert "Nhập hàng thành công" in await page.inner_text("#msg")

        # Lần 2: đã đăng nhập (giữ phiên trong hồ sơ trình duyệt) -> không cần đăng nhập lại
        ok, note = await up.import_xml(xml_path)
        assert ok, note

        # File sai -> BEEC báo lỗi -> trả lỗi kèm ảnh chụp màn hình
        bad = tmp_path / "sai.xml"
        bad.write_text("<khong-phai-hoa-don/>", encoding="utf-8")
        ok, note = await up.import_xml(bad)
        assert not ok and "File không đúng định dạng" in note
        assert list((tmp_path / "beec-loi").glob("*.png"))
    finally:
        await up.close()
