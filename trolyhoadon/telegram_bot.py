"""Bot Telegram: mẹ gửi PDF / ảnh chụp / XML hóa đơn, bot trả lại file XML gốc và kết quả."""

from __future__ import annotations

import asyncio
import io
import logging
import re
import zipfile
from datetime import date
from typing import Awaitable, Callable, Iterable, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from .config import Config
from .jobs import JobRunner
from .pipeline import Pipeline, ProcessResult
from .store import Store

log = logging.getLogger(__name__)

MAX_FILE = 20 * 1024 * 1024  # giới hạn tải file của bot Telegram

HUONG_DAN = (
    "📄 Cách dùng:\n"
    "• Gửi file PDF hóa đơn (bấm 📎 → chọn file, hoặc từ Zalo bấm Chia sẻ → Telegram → bot này).\n"
    "• Hoặc chụp ảnh hóa đơn rồi gửi.\n"
    "• Hoặc gửi luôn file XML nếu nhà cung cấp có gửi.\n"
    "Bot sẽ lấy file XML gốc từ cổng thuế, kiểm tra và gửi lại.\n\n"
    "Khi cổng thuế đòi mã captcha, bot gửi ảnh mã — mẹ gõ các ký tự trong ảnh rồi gửi.\n\n"
    "Lệnh khác:\n"
    "/thang – lấy tất cả hóa đơn mua vào của tháng này (gõ /thang 11/2026 cho tháng khác)\n"
    "/ganday – xem các hóa đơn vừa xử lý\n"
    "/dangnhaplai – đăng nhập lại cổng thuế (sau khi đổi mật khẩu)"
)


class TelegramAsker:
    """Hỏi captcha qua Telegram. Gửi tới 1 hoặc nhiều chat, ai trả lời trước thì dùng."""

    def __init__(self, front: "TelegramFront", chat_ids: Iterable[int], timeout: float = 15 * 60):
        self.front = front
        self.chat_ids = list(chat_ids)
        self.timeout = timeout

    async def ask(self, png: Optional[bytes], svg: str, attempt: int) -> Optional[str]:
        if not self.chat_ids:
            return None
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        for cid in self.chat_ids:
            self.front.pending[cid] = fut
        caption = "🔐 Cổng thuế cần mã xác nhận.\nMẹ gõ các ký tự trong hình rồi gửi nhé."
        if attempt > 1:
            caption = "❗ Mã vừa rồi chưa đúng. Mẹ gõ lại mã MỚI trong hình nhé."
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔄 Đổi mã khác", callback_data="cap:new"),
              InlineKeyboardButton("✖️ Để sau", callback_data="cap:cancel")]]
        )
        bot = self.front.app.bot
        try:
            for cid in self.chat_ids:
                if png:
                    await bot.send_photo(cid, photo=png, caption=caption, reply_markup=keyboard)
                else:
                    await bot.send_document(
                        cid, document=svg.encode("utf-8"), filename="captcha.svg", caption=caption, reply_markup=keyboard
                    )
            return await asyncio.wait_for(fut, self.timeout)
        except asyncio.TimeoutError:
            for cid in self.chat_ids:
                await bot.send_message(cid, "⌛ Hết 15 phút chờ mã captcha. Khi rảnh mẹ gửi lại hóa đơn nhé.")
            return None
        finally:
            for cid in self.chat_ids:
                if self.front.pending.get(cid) is fut:
                    self.front.pending.pop(cid, None)


class TelegramFront:
    def __init__(self, token: str, cfg: Config, store: Store, pipeline: Pipeline, jobs: JobRunner):
        self.cfg = cfg
        self.store = store
        self.pipeline = pipeline
        self.jobs = jobs
        self.pending: dict[int, asyncio.Future] = {}
        self._bad_pair: dict[int, int] = {}  # số lần nhập sai mã ghép đôi theo chat
        self.app = Application.builder().token(token).concurrent_updates(True).build()
        self.app.add_handler(CommandHandler("start", self.cmd_start))
        self.app.add_handler(CommandHandler(["huongdan", "help"], self.cmd_help))
        self.app.add_handler(CommandHandler("thang", self.cmd_month))
        self.app.add_handler(CommandHandler("ganday", self.cmd_recent))
        self.app.add_handler(CommandHandler("dangnhaplai", self.cmd_relogin))
        self.app.add_handler(CallbackQueryHandler(self.on_callback, pattern=r"^cap:"))
        self.app.add_handler(MessageHandler(filters.Document.ALL | filters.PHOTO, self.on_file))
        self.app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.on_text))
        self.app.add_error_handler(self.on_error)

    # ---------------- vòng đời

    async def start(self) -> None:
        await self.app.initialize()  # đã khởi tạo rồi thì bỏ qua -> gọi lại khi thử lại được
        if not self.app.running:
            await self.app.start()
        if not self.app.updater.running:
            await self.app.updater.start_polling(drop_pending_updates=False)
        me = await self.app.bot.get_me()
        log.info("Bot Telegram đang chạy: @%s", me.username)

    async def stop(self) -> None:
        try:
            if self.app.updater and self.app.updater.running:
                await self.app.updater.stop()
            if self.app.running:
                await self.app.stop()
            await self.app.shutdown()
        except Exception:
            log.debug("Lỗi khi tắt bot", exc_info=True)

    # ---------------- quyền

    def allowed_ids(self) -> set[int]:
        return set(self.cfg.allowed_chat_ids) | self.store.allowed_chats()

    def is_allowed(self, chat_id: int) -> bool:
        return chat_id in self.allowed_ids()

    async def _deny(self, update: Update) -> None:
        cid = update.effective_chat.id
        await update.effective_message.reply_text(
            "Bot này dùng riêng cho nhà thuốc.\n"
            f"Mã chat của bạn: {cid}\n"
            "Nếu bạn là người nhà, gõ /start <mã ghép đôi> (mã hiện trên cửa sổ chương trình ở máy tính)."
        )

    async def notify_admins(self, text: str, document_path=None) -> None:
        for cid in self.allowed_ids():
            try:
                await self.app.bot.send_message(cid, text)
                if document_path:
                    with open(document_path, "rb") as f:
                        await self.app.bot.send_document(cid, document=f, filename=document_path.name)
            except Exception:
                log.warning("Không gửi được tin cho chat %s", cid, exc_info=True)

    def asker_for_admins(self) -> TelegramAsker:
        return TelegramAsker(self, sorted(self.allowed_ids()))

    # ---------------- lệnh

    async def cmd_start(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        cid = update.effective_chat.id
        if self.is_allowed(cid):
            await update.effective_message.reply_text("👋 Chào mẹ! " + HUONG_DAN)
            return
        code = (ctx.args[0] if ctx.args else "").strip()
        expected = self.store.get_meta("pair_code")
        if self._bad_pair.get(cid, 0) >= 5:
            return  # đoán mã quá nhiều lần -> lờ đi
        if code and expected and code == expected:
            user = update.effective_user
            name = (user.full_name if user else "") or str(cid)
            self.store.add_chat(cid, name)
            self.store.set_meta("pair_code", None)
            log.info("Đã ghép đôi Telegram với %s (%s)", name, cid)
            await update.effective_message.reply_text("✅ Đã kết nối với máy tính nhà thuốc.\n\n" + HUONG_DAN)
            return
        if code:
            self._bad_pair[cid] = self._bad_pair.get(cid, 0) + 1
            log.warning("Chat %s nhập sai mã ghép đôi (%d lần)", cid, self._bad_pair[cid])
        await self._deny(update)

    async def cmd_help(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_allowed(update.effective_chat.id):
            return await self._deny(update)
        await update.effective_message.reply_text(HUONG_DAN)

    async def cmd_recent(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_allowed(update.effective_chat.id):
            return await self._deny(update)
        rows = self.store.recent_invoices(10)
        if not rows:
            await update.effective_message.reply_text("Chưa có hóa đơn nào.")
            return
        icon = {"ok": "✅", "canh_bao": "⚠️", "loi": "❌"}
        lines = []
        for r in rows:
            beec = " · BEEC ✅" if r.beec_status == "da_nhap" else ""
            total = f"{r.tong_tien:,}".replace(",", ".") + "đ" if r.tong_tien else ""
            lines.append(f"{icon.get(r.status, '•')} {r.seller_name or r.nbmst} – số {r.shdon} – {total}{beec}")
        await update.effective_message.reply_text("\n".join(lines))

    async def cmd_relogin(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_allowed(update.effective_chat.id):
            return await self._deny(update)
        self.pipeline.gdt.clear_login_block()
        self.pipeline.gdt.forget_token()
        await update.effective_message.reply_text("Đã xóa phiên cũ. Lần gửi hóa đơn tới bot sẽ hỏi captcha để đăng nhập lại.")

    async def cmd_month(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        cid = update.effective_chat.id
        if not self.is_allowed(cid):
            return await self._deny(update)
        today = date.today()
        year, month = today.year, today.month
        if ctx.args:
            m = re.fullmatch(r"(\d{1,2})[/-](\d{4})", ctx.args[0].strip())
            if not m or not 1 <= int(m.group(1)) <= 12:
                await update.effective_message.reply_text("Gõ theo dạng: /thang 11/2026")
                return
            month, year = int(m.group(1)), int(m.group(2))
        await update.effective_message.reply_text(f"⏳ Đang lấy danh sách hóa đơn tháng {month:02d}/{year}...")

        async def job() -> None:
            report = await self.pipeline.sync_month(year, month, TelegramAsker(self, [cid]))
            await self.app.bot.send_message(cid, report.text())
            if report.new_paths:
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                    for p in report.new_paths:
                        zf.write(p, arcname=p.name)
                buf.seek(0)
                await self.app.bot.send_document(cid, document=buf, filename=f"hoa-don-{year}-{month:02d}.zip")

        self.jobs.submit(job, on_error=self._error_reporter(cid))

    # ---------------- file & tin nhắn

    async def on_file(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        cid = update.effective_chat.id
        if not self.is_allowed(cid):
            return await self._deny(update)
        msg = update.effective_message
        if msg.document:
            tg_obj, name, size = msg.document, msg.document.file_name or "file", msg.document.file_size
        else:
            photo = msg.photo[-1]
            tg_obj, name, size = photo, "anh-hoa-don.jpg", photo.file_size
        if size and size > MAX_FILE:
            await msg.reply_text("File lớn quá 20MB, mẹ gửi file nhỏ hơn hoặc chụp ảnh nhé.")
            return
        waiting = self.jobs.pending
        await msg.reply_text(
            "⏳ Đã nhận, đang xử lý..." if waiting == 0 else f"⏳ Đã nhận. Đang làm {waiting} hóa đơn trước, chờ chút nhé."
        )

        async def job() -> None:
            tg_file = await tg_obj.get_file()
            data = bytes(await tg_file.download_as_bytearray())
            result = await self.pipeline.process(data, name, "telegram", TelegramAsker(self, [cid]))
            await self.send_result(cid, result, reply_to=msg.message_id)

        self.jobs.submit(job, on_error=self._error_reporter(cid))

    async def send_result(self, chat_id: int, result: ProcessResult, reply_to: Optional[int] = None) -> None:
        await self.app.bot.send_message(chat_id, result.text(), reply_to_message_id=reply_to)
        if result.xml_path and result.xml_path.exists():
            with open(result.xml_path, "rb") as f:
                await self.app.bot.send_document(chat_id, document=f, filename=result.xml_path.name)

    async def on_text(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        cid = update.effective_chat.id
        if not self.is_allowed(cid):
            return await self._deny(update)
        fut = self.pending.get(cid)
        text = (update.effective_message.text or "").strip()
        if fut is not None and not fut.done():
            answer = re.sub(r"\s+", "", text)
            fut.set_result(answer)
            await update.effective_message.reply_text("🔑 Đang đăng nhập cổng thuế...")
            return
        await update.effective_message.reply_text("Mẹ gửi file PDF hoặc ảnh chụp hóa đơn vào đây nhé. Gõ /huongdan để xem cách dùng.")

    async def on_callback(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        await query.answer()
        cid = update.effective_chat.id
        if not self.is_allowed(cid):
            return
        fut = self.pending.get(cid)
        if fut is None or fut.done():
            return
        fut.set_result("" if query.data == "cap:new" else None)

    def _error_reporter(self, chat_id: int) -> Callable[[BaseException], Awaitable[None]]:
        async def report(exc: BaseException) -> None:
            await self.app.bot.send_message(chat_id, f"❌ Có lỗi khi xử lý: {exc}")

        return report

    async def on_error(self, update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        log.error("Lỗi bot Telegram", exc_info=ctx.error)
