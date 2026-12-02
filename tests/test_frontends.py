import asyncio
from types import SimpleNamespace

import pytest

from trolyhoadon.jobs import JobRunner
from trolyhoadon.telegram_bot import TelegramAsker
from trolyhoadon.watcher import FolderWatcher

from .helpers import make_invoice_xml


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_photo(self, chat_id, photo, caption, reply_markup):
        self.sent.append(("photo", chat_id, caption))

    async def send_document(self, chat_id, document, filename, caption=None, reply_markup=None):
        self.sent.append(("doc", chat_id, filename))

    async def send_message(self, chat_id, text, **kw):
        self.sent.append(("msg", chat_id, text))


@pytest.mark.asyncio
async def test_telegram_asker_first_answer_wins():
    front = SimpleNamespace(pending={}, app=SimpleNamespace(bot=FakeBot()))
    asker = TelegramAsker(front, [111, 222])
    task = asyncio.create_task(asker.ask(b"\x89PNG", "<svg/>", 1))
    await asyncio.sleep(0.01)
    assert set(front.pending) == {111, 222}
    assert [s[0] for s in front.app.bot.sent] == ["photo", "photo"]
    front.pending[222].set_result("XYZ9")  # người thứ 2 trả lời trước
    assert await task == "XYZ9"
    assert front.pending == {}


@pytest.mark.asyncio
async def test_telegram_asker_timeout_and_svg_fallback():
    front = SimpleNamespace(pending={}, app=SimpleNamespace(bot=FakeBot()))
    asker = TelegramAsker(front, [111], timeout=0.05)
    assert await asker.ask(None, "<svg/>", 2) is None
    kinds = [s[0] for s in front.app.bot.sent]
    assert kinds == ["doc", "msg"] and front.pending == {}


def test_watcher_waits_until_file_is_stable(tmp_path):
    inbox = tmp_path / "in"
    inbox.mkdir()
    w = FolderWatcher(inbox, lambda p: None)
    f = inbox / "hd.pdf"
    f.write_bytes(b"%PDF-1.4 part")
    (inbox / "dang-tai.crdownload").write_bytes(b"x")
    (inbox / "ghi-chu.txt").write_bytes(b"x")
    assert w.scan_once() == []  # lần đầu: ghi nhận kích thước
    f.write_bytes(b"%PDF-1.4 part + more")  # vẫn đang chép
    assert w.scan_once() == []
    assert w.scan_once() == [f]  # đứng yên -> xử lý
    assert w.scan_once() == []  # không xử lý 2 lần
    w.release(f)


@pytest.mark.asyncio
async def test_job_runner_reports_errors():
    runner = JobRunner()
    stop = asyncio.Event()
    seen = []

    async def bad():
        raise RuntimeError("hỏng")

    async def good():
        seen.append("ok")

    async def on_error(exc):
        seen.append(str(exc))

    runner.submit(bad, on_error)
    runner.submit(good)
    task = asyncio.create_task(runner.run(stop))
    await asyncio.wait_for(runner.drain(), 5)
    stop.set()
    await task
    assert seen == ["hỏng", "ok"]


@pytest.mark.asyncio
async def test_app_processes_dropped_xml(cfg, monkeypatch):
    """Chạy cả chương trình (không Telegram): thả 1 file XML vào thư mục -> ra file trong '2. File XML'."""
    from trolyhoadon import app as appmod

    monkeypatch.setattr(appmod, "get_secret", lambda name: None)
    cfg.desktop_popups = False
    task = asyncio.create_task(appmod.run_app(cfg))
    await asyncio.sleep(0.2)
    (cfg.inbox_dir / "hoa-don.xml").write_bytes(make_invoice_xml(shdon=4321))
    out = None
    for _ in range(60):
        await asyncio.sleep(0.25)
        found = list(cfg.output_dir.rglob("*4321.xml"))
        if found:
            out = found[0]
            break
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert out is not None, "không thấy file XML đầu ra"
    assert not (cfg.inbox_dir / "hoa-don.xml").exists()
    assert list(cfg.done_dir.iterdir())
    assert "hoa-don.xml" in (cfg.root_dir / "Nhật ký xử lý.txt").read_text(encoding="utf-8")
