"""Dòng lệnh:  python -m trolyhoadon <lệnh>

  run                 chạy chương trình (bot Telegram + thư mục trên Desktop)
  setup               cài đặt: MST, mật khẩu cổng thuế, token bot, khóa API...
  doctor              kiểm tra cấu hình và kết nối
  read <file>         chỉ đọc thử thông tin từ PDF/ảnh/XML (không gọi cổng thuế)
  process <file>      xử lý 1 file ngay tại cửa sổ dòng lệnh
  sync <MM/YYYY>      lấy tất cả hóa đơn mua vào của 1 tháng
  captcha             thử lấy 1 captcha từ cổng thuế (kiểm tra kết nối)
  pair                tạo mã ghép đôi mới cho điện thoại (Telegram)
  apply-setup <json>  nạp cấu hình + mật khẩu từ file JSON (bộ cài dùng)
  make-installer      tạo file .cmd cài đặt 1 lần bấm cho máy nhà thuốc
  beec-record [url]   mở công cụ ghi thao tác BEEC (Playwright codegen)
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

from .config import SECRET_NAMES, ensure_config_file, get_secret, load_config, set_allowed_chats, set_secret, set_tax_code


class ConsoleAsker:
    """Hỏi captcha ngay trong cửa sổ dòng lệnh (mở ảnh captcha để xem)."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir

    async def ask(self, png: Optional[bytes], svg: str, attempt: int) -> Optional[str]:
        from .app import open_file

        path = self.data_dir / ("captcha.png" if png else "captcha.svg")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(png if png else svg.encode("utf-8"))
        print(f"\nẢnh captcha: {path}")
        open_file(path)
        if attempt > 1:
            print("Mã vừa rồi chưa đúng.")
        answer = await asyncio.to_thread(input, "Gõ mã captcha (Enter để đổi mã khác, gõ q để bỏ): ")
        answer = answer.strip()
        if answer.lower() == "q":
            return None
        return answer


def cmd_setup(args) -> int:
    from .models import normalize_mst

    path = ensure_config_file()
    cfg = load_config(path)
    print("=== CÀI ĐẶT TRỢ LÝ HÓA ĐƠN ===")
    print("(Nhấn Enter để giữ nguyên giá trị đang có)\n")

    current = cfg.tax_code or "chưa có"
    mst = input(f"1) MST hộ kinh doanh (tên đăng nhập hoadondientu.gdt.gov.vn) [{current}]: ").strip()
    if mst:
        if not normalize_mst(mst):
            print("   MST không hợp lệ (10 số, 10 số-3 số, hoặc 12 số). Bỏ qua.")
        else:
            set_tax_code(path, normalize_mst(mst))
            print("   Đã lưu MST.")

    def ask_secret(name: str, prompt: str, hidden: bool = True) -> None:
        have = "đã có" if get_secret(name) else "chưa có"
        value = (getpass.getpass if hidden else input)(f"{prompt} [{have}]: ").strip()
        if value:
            try:
                set_secret(name, value)
                print("   Đã lưu vào Windows Credential Manager.")
            except Exception as exc:
                print(f"   KHÔNG lưu được ({exc}). Có thể đặt biến môi trường TLHD_{name.upper()} thay thế.")

    ask_secret("gdt_password", "2) Mật khẩu cổng thuế (gõ sẽ không hiện chữ)")
    print("\n3) Bot Telegram: mở Telegram, nhắn @BotFather, gõ /newbot, đặt tên, rồi dán token vào đây.")
    ask_secret("telegram_token", "   Token bot Telegram", hidden=False)
    print("\n4) (Tùy chọn) Khóa API Claude để đọc ẢNH CHỤP hóa đơn — lấy ở console.anthropic.com.")
    ask_secret("anthropic_api_key", "   Khóa API Claude")
    print("\n5) (Tùy chọn) Tài khoản BEEC — chỉ cần nếu bật tự nhập vào BEEC trong config.toml.")
    ask_secret("beec_username", "   Tên đăng nhập BEEC", hidden=False)
    ask_secret("beec_password", "   Mật khẩu BEEC")

    print("\nXong. Chạy kiem-tra.bat để kiểm tra, rồi chay.bat để bắt đầu.")
    return 0


async def _doctor_async(cfg) -> int:
    import httpx

    from .gdt import GdtClient

    ok = True

    def line(good: bool, text: str) -> None:
        nonlocal ok
        ok = ok and good
        print(("[OK]   " if good else "[LỖI]  ") + text)

    line(bool(cfg.tax_code), f"MST hộ kinh doanh: {cfg.tax_code or 'chưa có'}")
    line(bool(get_secret("gdt_password")), "Mật khẩu cổng thuế đã lưu")
    print(f"       Thư mục thả hóa đơn: {cfg.inbox_dir}")
    print(f"       Thư mục XML:         {cfg.output_dir}")

    client = GdtClient(cfg.tax_code or "x", lambda: None, None, verify_tls=cfg.gdt_verify_tls)
    try:
        cap = await client.get_captcha()
        line(True, "Kết nối cổng thuế (lấy được captcha)")
        line(cap.png() is not None, "Vẽ được ảnh captcha")
    except Exception as exc:
        line(False, f"Kết nối cổng thuế: {exc}")
    finally:
        await client.aclose()

    token = get_secret("telegram_token")
    if cfg.telegram_enabled:
        if not token:
            line(False, "Chưa có token bot Telegram")
        else:
            try:
                async with httpx.AsyncClient(timeout=20) as c:
                    r = await c.get(f"https://api.telegram.org/bot{token}/getMe")
                data = r.json()
                line(bool(data.get("ok")), f"Bot Telegram: @{data.get('result', {}).get('username', '?')}")
            except Exception as exc:
                line(False, f"Bot Telegram: {exc}")

    if get_secret("anthropic_api_key"):
        print("[OK]   Có khóa API Claude (đọc được ảnh chụp)")
    else:
        print("[--]   Chưa có khóa API Claude: chỉ xử lý được PDF có chữ và XML, chưa đọc được ảnh chụp")

    if cfg.beec.enabled:
        try:
            import playwright  # noqa: F401

            line(True, "Đã cài Playwright (tự nhập BEEC)")
        except ImportError:
            line(False, "Chưa cài Playwright — chạy lại cai-dat.bat")
        line(bool(cfg.beec.import_steps), "Đã khai báo các bước nhập BEEC")
    else:
        print("[--]   Tự nhập BEEC đang tắt (mẹ nhập file XML bằng tay trong BEEC)")
    print("\nTất cả ổn." if ok else "\nCòn lỗi ở trên, sửa rồi chạy lại.")
    return 0 if ok else 1


def cmd_doctor(args) -> int:
    cfg = load_config()
    return asyncio.run(_doctor_async(cfg))


def cmd_read(args) -> int:
    from .extract_text import extract_from_text, has_text_layer, pdf_text
    from .pipeline import detect_kind
    from .xml_invoice import parse_invoice_xml, summary_line, xml_from_zip

    data = Path(args.file).read_bytes()
    kind = detect_kind(data, args.file)
    print(f"Loại file: {kind}")
    if kind in ("xml", "zip"):
        xml = xml_from_zip(data) if kind == "zip" else data
        print(summary_line(parse_invoice_xml(xml)))
        return 0
    if kind == "pdf":
        text = pdf_text(data)
        if not has_text_layer(text):
            print("PDF không có chữ (bản scan) — cần AI đọc ảnh.")
            return 1
        inv = extract_from_text(text)
    elif kind == "image":
        cfg = load_config()
        from .vision import VisionExtractor

        inv = asyncio.run(VisionExtractor(get_secret("anthropic_api_key"), cfg.vision_model).extract(data))
    else:
        print("Không nhận ra loại file.")
        return 1
    for k, v in inv.__dict__.items():
        print(f"  {k:15} {v}")
    print(f"  => {inv.ref().label() if inv.ref() else 'CHƯA ĐỦ thông tin: ' + ', '.join(inv.missing())}")
    return 0


async def _with_pipeline(fn):
    from .app import build_pipeline

    cfg = load_config()
    cfg.ensure_dirs()
    pipeline, store, beec = build_pipeline(cfg)
    try:
        return await fn(pipeline, ConsoleAsker(cfg.data_dir))
    finally:
        if beec is not None:
            await beec.close()
        await pipeline.gdt.aclose()
        store.close()


def cmd_process(args) -> int:
    data = Path(args.file).read_bytes()

    async def go(pipeline, asker):
        res = await pipeline.process(data, Path(args.file).name, "dong-lenh", asker)
        print("\n" + res.text())
        if res.xml_path:
            print(f"\nFile XML: {res.xml_path}")
        return 0 if res.ok else 1

    return asyncio.run(_with_pipeline(go))


def cmd_sync(args) -> int:
    m = re.fullmatch(r"(\d{1,2})[/-](\d{4})", args.month.strip())
    if not m:
        print("Gõ tháng theo dạng MM/YYYY, ví dụ 11/2026")
        return 2

    async def go(pipeline, asker):
        report = await pipeline.sync_month(int(m.group(2)), int(m.group(1)), asker)
        print("\n" + report.text())
        return 0

    return asyncio.run(_with_pipeline(go))


def cmd_captcha(args) -> int:
    from .app import open_file
    from .gdt import GdtClient

    async def go():
        cfg = load_config()
        client = GdtClient(cfg.tax_code or "x", lambda: None, None, verify_tls=cfg.gdt_verify_tls)
        try:
            cap = await client.get_captcha()
        finally:
            await client.aclose()
        png = cap.png()
        out = Path(tempfile.gettempdir()) / ("captcha-thu.png" if png else "captcha-thu.svg")
        out.write_bytes(png or cap.svg.encode("utf-8"))
        print(f"Lấy captcha thành công: {out}")
        open_file(out)

    asyncio.run(go())
    return 0


def cmd_pair(args) -> int:
    import random

    from .store import Store

    cfg = load_config()
    cfg.ensure_dirs()
    store = Store(cfg.db_path)
    code = f"{random.SystemRandom().randint(0, 999999):06d}"
    store.set_meta("pair_code", code)
    paired = store.allowed_chats()
    store.close()
    print(f"Mã ghép đôi mới: {code}")
    print(f"Trên điện thoại, mở bot Telegram và gõ:  /start {code}")
    print(f"(Đang có {len(paired)} điện thoại đã ghép đôi. Chương trình phải đang chạy thì bot mới trả lời.)")
    return 0


def cmd_beec_record(args) -> int:
    cfg = load_config()
    url = args.url or cfg.beec.start_url
    if not url:
        print("Cho biết địa chỉ trang BEEC, ví dụ: ghi-buoc-beec.bat https://<dia-chi-BEEC>")
        return 2
    print("Đang mở Chrome. Hãy làm 1 lần thao tác nhập file XML trong BEEC;")
    print("cửa sổ 'Playwright Inspector' sẽ hiện các bước + selector để chép vào config.toml.")
    return subprocess.call([sys.executable, "-m", "playwright", "codegen", "--channel", cfg.beec.browser_channel or "chrome", url])


def cmd_apply_setup(args) -> int:
    """Nạp cấu hình từ file JSON (do bộ cài tạo) rồi xóa file đó."""
    from .models import normalize_mst

    src = Path(args.file)
    try:
        data = json.loads(src.read_text(encoding="utf-8-sig"))
        path = ensure_config_file()
        done = []
        mst = normalize_mst(str(data.get("tax_code") or ""))
        if mst:
            set_tax_code(path, mst)
            done.append("MST")
        chats = [int(c) for c in data.get("allowed_chat_ids") or []]
        if chats:
            set_allowed_chats(path, chats)
            done.append(f"{len(chats)} tài khoản Telegram")
        for name, value in (data.get("secrets") or {}).items():
            if name in SECRET_NAMES and value:
                set_secret(name, str(value))
                done.append(SECRET_NAMES[name])
        code = str(data.get("pair_code") or "").strip()
        if code.isdigit():
            from .store import Store

            cfg = load_config(path)
            store = Store(cfg.db_path)
            store.set_meta("pair_code", code)
            store.close()
            done.append("mã ghép đôi điện thoại")
        print("Đã nạp: " + (", ".join(done) if done else "(không có gì)"))
        return 0
    finally:
        if args.delete:
            try:
                src.unlink()
            except OSError:
                pass


def build_installer(config: dict) -> str:
    """Tạo nội dung file .cmd cài đặt 1 lần bấm (chứa cấu hình RIÊNG — không đưa lên git)."""
    ps1 = (Path(__file__).resolve().parent.parent / "cai-dat.ps1").read_text(encoding="utf-8-sig")
    payload = json.dumps(config, ensure_ascii=False)
    if "'@" in payload:
        raise ValueError("Cấu hình chứa chuỗi '@ không dùng được.")
    header = (
        "<# : Bo cai Tro ly hoa don\r\n"
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "title Cai dat Tro ly hoa don\r\n"
        "powershell -NoProfile -ExecutionPolicy Bypass -Command \"$s = Get-Content -LiteralPath '%~f0' -Raw -Encoding UTF8; & ([ScriptBlock]::Create($s))\"\r\n"
        "echo.\r\n"
        "pause\r\n"
        "exit /b\r\n"
        "#>\r\n"
    )
    body = f"$TlhdConfigJson = @'\n{payload}\n'@\n" + ps1
    return header + body.replace("\r\n", "\n").replace("\n", "\r\n")


def cmd_make_installer(args) -> int:
    from .models import normalize_mst

    token = args.token or get_secret("telegram_token") or input("Token bot Telegram: ").strip()
    mst = normalize_mst(args.mst or input("MST hộ kinh doanh: ").strip())
    if not token or not mst:
        print("Cần token bot và MST hợp lệ.")
        return 2
    secrets = {"telegram_token": token}
    if args.ask_password:
        pw = getpass.getpass("Mật khẩu cổng thuế (Enter để bỏ qua, gửi sau bằng /matkhau): ").strip()
        if pw:
            secrets["gdt_password"] = pw
    chats = [int(x) for x in re.findall(r"-?\d+", args.chat_ids or "")]
    import random

    pair_code = f"{random.SystemRandom().randint(0, 99_999_999):08d}"
    config = {"tax_code": mst, "allowed_chat_ids": chats, "pair_code": pair_code, "secrets": secrets}
    out = Path(args.out)
    out.write_bytes(build_installer(config).encode("utf-8"))  # UTF-8 KHÔNG BOM (cmd đọc dòng đầu)
    print(f"Đã tạo: {out}  (file này chứa token/mật khẩu — KHÔNG đưa lên git, xóa sau khi cài)")
    print(f"Mã ghép đôi điện thoại (dùng sau khi cài): /start {pair_code}")
    return 0


def acquire_single_instance(data_dir: Path):
    """Chỉ cho chạy 1 bản (tránh 2 bot cùng nhận tin). Trả None nếu đã có bản đang chạy."""
    import os

    if os.name == "nt":
        import ctypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        handle = k32.CreateMutexW(None, False, "Local\\TroLyHoaDon")
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return None
        return handle
    import fcntl

    data_dir.mkdir(parents=True, exist_ok=True)
    f = open(data_dir / "dang-chay.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def cmd_run(args) -> int:
    from .app import run_app, setup_logging

    cfg = load_config()
    lock = acquire_single_instance(cfg.data_dir)
    if lock is None:
        print("Trợ lý hóa đơn đang chạy ở một cửa sổ khác rồi.")
        return 3
    setup_logging(cfg, verbose=args.verbose)
    try:
        asyncio.run(run_app(cfg))
    except KeyboardInterrupt:
        print("Đã tắt.")
    return 0


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    p = argparse.ArgumentParser(prog="trolyhoadon", description="Trợ lý lấy XML hóa đơn đầu vào cho nhà thuốc")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("-v", "--verbose", action="store_true")
    r.set_defaults(fn=cmd_run)
    sub.add_parser("setup").set_defaults(fn=cmd_setup)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    rd = sub.add_parser("read")
    rd.add_argument("file")
    rd.set_defaults(fn=cmd_read)
    pr = sub.add_parser("process")
    pr.add_argument("file")
    pr.set_defaults(fn=cmd_process)
    sy = sub.add_parser("sync")
    sy.add_argument("month")
    sy.set_defaults(fn=cmd_sync)
    sub.add_parser("captcha").set_defaults(fn=cmd_captcha)
    sub.add_parser("pair").set_defaults(fn=cmd_pair)
    ap = sub.add_parser("apply-setup")
    ap.add_argument("file")
    ap.add_argument("--delete", action="store_true")
    ap.set_defaults(fn=cmd_apply_setup)
    mi = sub.add_parser("make-installer")
    mi.add_argument("--out", default="CaiDat-TroLyHoaDon.cmd")
    mi.add_argument("--token")
    mi.add_argument("--mst")
    mi.add_argument("--chat-ids", default="")
    mi.add_argument("--ask-password", action="store_true")
    mi.set_defaults(fn=cmd_make_installer)
    br = sub.add_parser("beec-record")
    br.add_argument("url", nargs="?")
    br.set_defaults(fn=cmd_beec_record)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
