"""Mô phỏng mẹ dùng bot Telegram: ghép đôi -> gửi PDF -> gõ captcha -> nhận XML."""

import asyncio
from types import SimpleNamespace

import pytest

from trolyhoadon.jobs import JobRunner
from trolyhoadon.telegram_bot import TelegramFront

from .fake_portal import FakePortal
from .helpers import make_invoice_xml
from .test_pipeline import make_pipeline


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append(("msg", chat_id, text))

    async def send_photo(self, chat_id, photo, caption=None, reply_markup=None):
        self.sent.append(("photo", chat_id, caption))

    async def send_document(self, chat_id, document, filename=None, caption=None, reply_markup=None):
        data = document.read() if hasattr(document, "read") else document
        self.sent.append(("doc", chat_id, filename, data))


class Msg:
    def __init__(self, chat, text=None, document=None, photo=None):
        self.chat_id = chat
        self.text = text
        self.document = document
        self.photo = photo or []
        self.message_id = 1
        self.replies = []

    async def reply_text(self, text, **kw):
        self.replies.append(text)


def update(msg, user_name="Mẹ"):
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=msg.chat_id),
        effective_message=msg,
        effective_user=SimpleNamespace(full_name=user_name),
        callback_query=None,
    )


def tg_document(data: bytes, name: str):
    async def get_file():
        async def download_as_bytearray():
            return bytearray(data)

        return SimpleNamespace(download_as_bytearray=download_as_bytearray)

    return SimpleNamespace(file_name=name, file_size=len(data), get_file=get_file)


@pytest.mark.asyncio
async def test_pair_send_pdf_type_captcha_get_xml(cfg, sample_pdf):
    from trolyhoadon.extract_text import extract_from_text, pdf_text

    ex = extract_from_text(pdf_text(sample_pdf))
    portal = FakePortal()
    xml = make_invoice_xml(seller_mst=ex.seller_mst, buyer_mst=ex.buyer_mst, khhdon=ex.khhdon, shdon=ex.shdon,
                           total=ex.tong_tien, seller_name=ex.seller_name)
    portal.add_invoice(xml, {"nbmst": ex.seller_mst, "khmshdon": 1, "khhdon": ex.khhdon, "shdon": ex.shdon, "tthai": 1})
    pipeline, store = make_pipeline(cfg, portal, tax_code=ex.buyer_mst)
    jobs = JobRunner()
    front = TelegramFront("123456:TEST-TOKEN", cfg, store, pipeline, jobs)
    bot = FakeBot()
    front.app = SimpleNamespace(bot=bot)
    stop = asyncio.Event()
    runner = asyncio.create_task(jobs.run(stop))
    MOM = 555

    # Người lạ / chưa ghép đôi -> bị từ chối
    m = Msg(MOM, text="xin chào")
    await front.on_text(update(m), SimpleNamespace(args=[]))
    assert "dùng riêng cho nhà thuốc" in m.replies[0]

    # Ghép đôi bằng mã
    store.set_meta("pair_code", "246810")
    m = Msg(MOM)
    await front.cmd_start(update(m), SimpleNamespace(args=["246810"]))
    assert "Đã kết nối" in m.replies[0] and front.is_allowed(MOM)

    # Gửi PDF
    m = Msg(MOM, document=tg_document(sample_pdf, "hoa don.pdf"))
    await front.on_file(update(m), SimpleNamespace(args=[]))
    assert "Đã nhận" in m.replies[0]

    # Bot gửi ảnh captcha -> mẹ gõ mã
    for _ in range(100):
        await asyncio.sleep(0.02)
        if MOM in front.pending:
            break
    assert bot.sent[-1][0] == "photo"
    reply = Msg(MOM, text=" AB 12CD ")
    await front.on_text(update(reply), SimpleNamespace(args=[]))
    assert "Đang đăng nhập" in reply.replies[0]

    await asyncio.wait_for(jobs.drain(), 10)
    kinds = [s[0] for s in bot.sent]
    assert kinds[-2:] == ["msg", "doc"]
    assert "Đã lấy được XML gốc" in bot.sent[-2][2]
    assert bot.sent[-1][3] == xml and bot.sent[-1][2].endswith(f"{ex.shdon:08d}.xml")

    # /ganday
    m = Msg(MOM)
    await front.cmd_recent(update(m), SimpleNamespace(args=[]))
    assert str(ex.shdon) in m.replies[0]

    stop.set()
    await runner
    store.close()


@pytest.mark.asyncio
async def test_pair_code_guessing_is_limited(cfg):
    portal = FakePortal()
    pipeline, store = make_pipeline(cfg, portal)
    front = TelegramFront("123456:TEST-TOKEN", cfg, store, pipeline, JobRunner())
    front.app = SimpleNamespace(bot=FakeBot())
    store.set_meta("pair_code", "111111")
    for guess in range(5):
        await front.cmd_start(update(Msg(777)), SimpleNamespace(args=[f"00000{guess}"]))
    m = Msg(777)
    await front.cmd_start(update(m), SimpleNamespace(args=["111111"]))  # đúng mã nhưng đã đoán sai 5 lần
    assert m.replies == [] and not front.is_allowed(777)
    store.close()
