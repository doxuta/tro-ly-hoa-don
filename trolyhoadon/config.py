"""Đọc cấu hình (config.toml) và mật khẩu (lưu trong Windows Credential Manager)."""

from __future__ import annotations

import logging
import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

APP_NAME = "TroLyHoaDon"
SECRET_NAMES = {
    "gdt_password": "Mật khẩu cổng thuế (hoadondientu.gdt.gov.vn)",
    "telegram_token": "Token bot Telegram",
    "anthropic_api_key": "Khóa API Claude (để đọc ảnh chụp)",
    "beec_username": "Tên đăng nhập BEEC",
    "beec_password": "Mật khẩu BEEC",
}


def app_dir() -> Path:
    """Thư mục cài chương trình (chứa config.toml)."""
    env = os.environ.get("TLHD_HOME")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent


def desktop_dir() -> Path:
    """Desktop thật của Windows (kể cả khi Desktop nằm trong OneDrive)."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", wintypes.DWORD),
                    ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8),
                ]

            folder_id = GUID(
                0xB4BFCC3A, 0xDB2C, 0x424C, (ctypes.c_ubyte * 8)(0xB0, 0x29, 0x7F, 0xE9, 0x9A, 0x87, 0xC6, 0x41)
            )
            ptr = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.byref(ptr)) == 0:
                value = ptr.value
                ctypes.windll.ole32.CoTaskMemFree(ptr)
                if value:
                    return Path(value)
        except Exception:  # pragma: no cover - chỉ chạy trên Windows
            log.debug("Không lấy được Desktop qua Windows API", exc_info=True)
    return Path.home() / "Desktop"


# ------------------------------------------------------------------ mật khẩu


def get_secret(name: str) -> Optional[str]:
    env = os.environ.get("TLHD_" + name.upper())
    if env:
        return env
    try:
        import keyring

        return keyring.get_password(APP_NAME, name)
    except Exception:
        log.debug("Không đọc được keyring cho %s", name, exc_info=True)
        return None


def set_secret(name: str, value: Optional[str]) -> None:
    import keyring

    if value:
        keyring.set_password(APP_NAME, name, value)
    else:
        try:
            keyring.delete_password(APP_NAME, name)
        except Exception:
            pass


# ------------------------------------------------------------------ cấu hình


@dataclass
class BeecConfig:
    enabled: bool = False
    start_url: str = ""
    browser_channel: str = "chrome"
    headless: bool = False
    logged_in_selector: str = ""
    timeout_ms: int = 20000
    import_on_sync: bool = False
    login_steps: list = field(default_factory=list)
    import_steps: list = field(default_factory=list)


@dataclass
class Config:
    app_dir: Path
    tax_code: str
    root_dir: Path
    inbox_dir: Path
    output_dir: Path
    done_dir: Path
    error_dir: Path
    data_dir: Path
    telegram_enabled: bool = True
    allowed_chat_ids: list = field(default_factory=list)
    watch_folder: bool = True
    desktop_popups: bool = True
    vision_model: str = "claude-sonnet-5-5"
    gdt_min_delay: float = 1.0
    gdt_verify_tls: bool = True
    gdt_user_agent: str = ""
    beec: BeecConfig = field(default_factory=BeecConfig)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "trolyhoadon.db"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "nhat-ky"

    def ensure_dirs(self) -> None:
        for d in (self.root_dir, self.inbox_dir, self.output_dir, self.done_dir, self.error_dir, self.data_dir, self.log_dir):
            d.mkdir(parents=True, exist_ok=True)


def config_path(base: Optional[Path] = None) -> Path:
    return (base or app_dir()) / "config.toml"


def ensure_config_file(base: Optional[Path] = None) -> Path:
    """Tạo config.toml từ config.example.toml nếu chưa có."""
    path = config_path(base)
    if not path.exists():
        template = Path(__file__).resolve().parent.parent / "config.example.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    return path


def set_config_value(path: Path, section: str, key: str, toml_value: str) -> None:
    """Đặt 'key = value' trong mục [section] của config.toml, giữ nguyên các dòng khác và chú thích."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    header = f"[{section}]"
    new_line = f"{key} = {toml_value}"
    start = next((i for i, ln in enumerate(lines) if ln.strip() == header), None)
    if start is None:
        lines += ["", header, new_line]
    else:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
        for i in range(start + 1, end):
            stripped = lines[i].lstrip()
            if stripped.startswith(key) and stripped[len(key):].lstrip().startswith("="):
                lines[i] = new_line
                break
        else:
            lines.insert(start + 1, new_line)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def set_tax_code(path: Path, mst: str) -> None:
    import json

    set_config_value(path, "business", "tax_code", json.dumps(mst))


def set_allowed_chats(path: Path, chat_ids: list) -> None:
    set_config_value(path, "telegram", "allowed_chat_ids", "[" + ", ".join(str(int(c)) for c in chat_ids) + "]")


def load_config(path: Optional[Path] = None) -> Config:
    path = path or config_path()
    raw: dict = {}
    if path.exists():
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    base = path.parent
    business = raw.get("business", {})
    folders = raw.get("folders", {})
    telegram = raw.get("telegram", {})
    vision = raw.get("vision", {})
    gdt = raw.get("gdt", {})
    beec_raw = raw.get("beec", {})
    desktop = raw.get("desktop", {})

    root = Path(folders.get("root") or (desktop_dir() / "Hóa đơn"))
    inbox = Path(folders.get("inbox") or (root / "1. Thả hóa đơn vào đây"))
    output = Path(folders.get("output") or (root / "2. File XML"))
    data_dir = Path(folders.get("data") or (base / "du-lieu"))

    beec = BeecConfig(
        enabled=bool(beec_raw.get("enabled", False)),
        start_url=str(beec_raw.get("start_url", "")),
        browser_channel=str(beec_raw.get("browser_channel", "chrome")),
        headless=bool(beec_raw.get("headless", False)),
        logged_in_selector=str(beec_raw.get("logged_in_selector", "")),
        timeout_ms=int(beec_raw.get("timeout_ms", 20000)),
        import_on_sync=bool(beec_raw.get("import_on_sync", False)),
        login_steps=list(beec_raw.get("login_steps", [])),
        import_steps=list(beec_raw.get("import_steps", [])),
    )
    return Config(
        app_dir=base,
        tax_code=str(business.get("tax_code", "")).strip(),
        root_dir=root,
        inbox_dir=inbox,
        output_dir=output,
        done_dir=Path(folders.get("done") or (inbox / "Đã xử lý")),
        error_dir=Path(folders.get("errors") or (inbox / "Lỗi - cần xem lại")),
        data_dir=data_dir,
        telegram_enabled=bool(telegram.get("enabled", True)),
        allowed_chat_ids=[int(x) for x in telegram.get("allowed_chat_ids", [])],
        watch_folder=bool(desktop.get("watch_folder", True)),
        desktop_popups=bool(desktop.get("popups", True)),
        vision_model=str(vision.get("model", "claude-sonnet-5-5")),
        gdt_min_delay=float(gdt.get("min_delay_seconds", 1.0)),
        gdt_verify_tls=bool(gdt.get("verify_tls", True)),
        gdt_user_agent=str(gdt.get("user_agent", "")),
        beec=beec,
    )


def is_windows() -> bool:
    return sys.platform.startswith("win")
