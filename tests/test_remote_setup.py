"""Cài đặt từ xa: bộ cài 1 lần bấm, nạp cấu hình, lệnh quản trị qua bot, duyệt điện thoại mới."""

import json
import tomllib
from types import SimpleNamespace

import pytest

from trolyhoadon import __main__ as cli
from trolyhoadon.config import load_config, set_allowed_chats, set_tax_code
from trolyhoadon.jobs import JobRunner
from trolyhoadon.telegram_bot import TelegramFront, setup_missing

from .fake_portal import FakePortal
from .test_pipeline import make_pipeline
from .test_telegram_flow import FakeBot, Msg, update


def test_config_editing_keeps_comments(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text((cli.Path(cli.__file__).resolve().parent.parent / "config.example.toml").read_text(encoding="utf-8"), encoding="utf-8")
    set_tax_code(path, "8000000001")
    set_allowed_chats(path, [111, -222])
    text = path.read_text(encoding="utf-8")
    data = tomllib.loads(text)
    assert data["business"]["tax_code"] == "8000000001"
    assert data["telegram"]["allowed_chat_ids"] == [111, -222]
    assert "# MST của hộ kinh doanh" in text and data["beec"]["enabled"] is False


def test_apply_setup_writes_config_and_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("TLHD_HOME", str(tmp_path))
    saved = {}
    monkeypatch.setattr(cli, "set_secret", lambda name, value: saved.__setitem__(name, value))
    src = tmp_path / "cau-hinh.json"
    src.write_text(json.dumps({
        "tax_code": "8000000001",
        "allowed_chat_ids": [123456789],
        "secrets": {"telegram_token": "123:ABC", "gdt_password": "mk", "khong_ho_tro": "x"},
    }), encoding="utf-8")
    assert cli.main(["apply-setup", str(src), "--delete"]) == 0
    cfg = load_config(tmp_path / "config.toml")
    assert cfg.tax_code == "8000000001" and cfg.allowed_chat_ids == [123456789]
    assert saved == {"telegram_token": "123:ABC", "gdt_password": "mk"}
    assert not src.exists()  # file chứa mật khẩu bị xóa sau khi nạp


def test_apply_setup_presets_pair_code(tmp_path, monkeypatch):
    from trolyhoadon.store import Store

    monkeypatch.setenv("TLHD_HOME", str(tmp_path))
    src = tmp_path / "c.json"
    src.write_text(json.dumps({"tax_code": "8000000001", "pair_code": "12345678"}), encoding="utf-8")
    assert cli.main(["apply-setup", str(src)]) == 0
    cfg = load_config(tmp_path / "config.toml")
    store = Store(cfg.db_path)
    assert store.get_meta("pair_code") == "12345678"
    store.close()


def test_installer_file_is_a_valid_batch_powershell_hybrid():
    text = cli.build_installer({"tax_code": "8000000001", "allowed_chat_ids": [1], "secrets": {"telegram_token": "1:A"}})
    data = text.encode("utf-8")
    assert not data.startswith(b"\xef\xbb\xbf")  # không BOM: cmd phải đọc được dòng đầu
    assert text.startswith("<# :") and "\r\n#>\r\n" in text
    batch_part, ps_part = text.split("\r\n#>\r\n", 1)
    assert "exit /b" in batch_part and all(ord(c) < 128 for c in batch_part)
    assert "#>" not in ps_part and "<#" not in ps_part  # không phá khối chú thích của PowerShell
    assert ps_part.startswith("$TlhdConfigJson = @'\r\n{") and "\r\n'@\r\n" in ps_part
    payload = ps_part.split("@'\r\n", 1)[1].split("\r\n'@", 1)[0]
    assert json.loads(payload)["secrets"]["telegram_token"] == "1:A"
    assert "\n" not in text.replace("\r\n", "")  # toàn bộ xuống dòng kiểu Windows
    assert "function Get-Code" in ps_part and "Set-Autostart" in ps_part


def test_installer_script_is_ascii():
    ps1 = (cli.Path(cli.__file__).resolve().parent.parent / "cai-dat.ps1").read_bytes()
    assert all(b < 128 for b in ps1)  # PowerShell 5.1 đọc .ps1 không BOM theo ANSI -> giữ ASCII


def test_single_instance_lock(tmp_path):
    first = cli.acquire_single_instance(tmp_path)
    assert first is not None
    assert cli.acquire_single_instance(tmp_path) is None
    first.close()
    again = cli.acquire_single_instance(tmp_path)
    assert again is not None
    again.close()


class DeletableMsg(Msg):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.deleted = False

    async def delete(self):
        self.deleted = True


def make_front(cfg, admins=(555,)):
    portal = FakePortal()
    pipeline, store = make_pipeline(cfg, portal)
    for a in admins:
        store.add_chat(a, "Tai")
    front = TelegramFront("123456:TEST-TOKEN", cfg, store, pipeline, JobRunner())
    front.app = SimpleNamespace(bot=FakeBot())
    return front, store


@pytest.mark.asyncio
async def test_password_command_saves_and_deletes_message(cfg, monkeypatch):
    saved = {}
    monkeypatch.setattr("trolyhoadon.telegram_bot.set_secret", lambda n, v: saved.__setitem__(n, v))
    front, store = make_front(cfg)
    front.pipeline.gdt._token = "cu"
    m = DeletableMsg(555, text="/matkhau  Mat Khau 123 ")
    await front.cmd_password(update(m), SimpleNamespace(args=["Mat", "Khau", "123"]))
    assert saved == {"gdt_password": "Mat Khau 123"}
    assert m.deleted and front.pipeline.gdt._token is None
    assert "Đã lưu mật khẩu" in front.app.bot.sent[-1][2] and "Mat Khau" not in front.app.bot.sent[-1][2]

    stranger = DeletableMsg(999, text="/matkhau hack")
    await front.cmd_password(update(stranger), SimpleNamespace(args=["hack"]))
    assert saved == {"gdt_password": "Mat Khau 123"}  # người lạ không đổi được
    store.close()


@pytest.mark.asyncio
async def test_mst_and_check_commands(cfg):
    front, store = make_front(cfg)
    m = Msg(555, text="/mst 0 3 0 0 1 2 3 4 5 6")
    await front.cmd_mst(update(m), SimpleNamespace(args=[]))
    assert "0300123456" in m.replies[0]
    assert load_config(cfg.app_dir / "config.toml").tax_code == "0300123456"
    assert front.pipeline.gdt.username == "0300123456"

    m = Msg(555, text="/kiemtra")
    await front.cmd_check(update(m), SimpleNamespace(args=[]))
    report = m.replies[0]
    assert "MST: 0300123456" in report and "Mật khẩu cổng thuế: ✅" in report and "Kết nối cổng thuế: ✅" in report
    assert setup_missing(cfg, front.pipeline) == []
    store.close()


@pytest.mark.asyncio
async def test_new_phone_needs_approval_from_paired_phone(cfg):
    front, store = make_front(cfg, admins=(555,))
    bot = front.app.bot
    mom = Msg(777)
    await front.cmd_start(update(mom, user_name="Kim Hiền"), SimpleNamespace(args=[]))
    assert "Đã gửi yêu cầu" in mom.replies[0] and not front.is_allowed(777)
    request = bot.sent[-1]
    assert request[1] == 555 and "Kim Hiền" in request[2]

    edits = []

    async def answer():
        return None

    async def edit(text):
        edits.append(text)

    query = SimpleNamespace(data="join:y:777", answer=answer, edit_message_text=edit)
    upd = SimpleNamespace(effective_chat=SimpleNamespace(id=555), callback_query=query)
    await front.on_join_decision(upd, SimpleNamespace(args=[]))
    assert front.is_allowed(777) and "Đã cho phép Kim Hiền" in edits[0]
    assert bot.sent[-1][1] == 777 and "Đã được cho phép" in bot.sent[-1][2]

    # Người lạ không tự duyệt được cho mình
    query2 = SimpleNamespace(data="join:y:888", answer=answer, edit_message_text=edit)
    await front.on_join_decision(SimpleNamespace(effective_chat=SimpleNamespace(id=888), callback_query=query2), None)
    assert not front.is_allowed(888)
    store.close()
