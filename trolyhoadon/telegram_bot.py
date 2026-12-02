"""Bot Telegram: mẹ gửi PDF / ảnh chụp / XML hóa đơn, bot trả lại file XML gốc và kết quả."""

from __future__ import annotations

import asyncio
import io
import logging
import re
import socket
import time
import zipfile
from datetime import date
from typing import Awaitable, Callable, Iterable, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from . import __version__
from .config import Config, config_path, set_secret, set_tax_code
from .models import normalize_mst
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
    "/kiemtra – xem máy tính nhà thuốc đã cài đủ chưa\n"
    "/dangnhaplai – đăng nhập lại cổng thuế (sau khi đổi mật khẩu)"
)

HUONG_DAN_QUAN_TRI = (
    "🔧 Cài đặt từ xa (gõ trên điện thoại, không cần đụng vào máy tính):\n"
    "/matkhau <mật khẩu> – lưu mật khẩu cổng thuế (bot xóa tin nhắn ngay)\n"
    "/mst <số> – đổi MST hộ kinh doanh\n"
    "/khoaapi <khóa> – khóa API Claude để đọc ẢNH CHỤP hóa đơn (tùy chọn)\n"
    "/kiemtra – xem còn thiếu gì"
)


def setup_missing(cfg: Config, pipeline: Pipeline) -> list[str]:
    """Những thứ còn thiếu để lấy được hóa đơn (dùng cho /kiemtra và tin báo cài xong)."""
    missing = []
    if not cfg.tax_code:
        missing.append("MST hộ kinh doanh → gửi /mst <số>")
    if not pipeline.gdt.has_password():
        missing.append("mật khẩu cổng thuế → gửi /matkhau <mật khẩu>")
    return missing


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
        self._join_names: dict[int, str] = {}  # người lạ đang chờ duyệt
        self._join_asked: dict[int, float] = {}
        self.app = Application.builder().token(token).concurrent_updates(True).build()
        self.app.add_handler(CommandHandler("start", self.cmd_start))
        self.app.add_handler(CommandHandler(["huongdan", "help"], self.cmd_help))
        self.app.add_handler(CommandHandler("thang", self.cmd_month))
        self.app.add_handler(CommandHandler("ganday", self.cmd_recent))
        self.app.add_handler(CommandHandler("dangnhaplai", self.cmd_relogin))
        self.app.add_handler(CommandHandler("matkhau", self.cmd_password))
        self.app.add_handler(CommandHandler("mst", self.cmd_mst))
        self.app.add_handler(CommandHandler("khoaapi", self.cmd_api_key))
        self.app.add_handler(CommandHandler("kiemtra", self.cmd_check))
        self.app.add_handler(CallbackQueryHandler(self.on_callback, pattern=r"^cap:"))
        self.app.add_handler(CallbackQueryHandler(self.on_join_decision, pattern=r"^join:"))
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
        admins = self.allowed_ids()
        if admins:
            await self._ask_admins_to_approve(update, admins)
            return
        await self._deny(update)

    async def _ask_admins_to_approve(self, update: Update, admins: set[int]) -> None:
        cid = update.effective_chat.id
        user = update.effective_user
        name = ((user.full_name if user else "") or str(cid))[:60]
        now = time.time()
        if now - self._join_asked.get(cid, 0) < 600:
            await update.effective_message.reply_text("Đã gửi yêu cầu rồi, chờ chủ nhà thuốc duyệt nhé.")
            return
        self._join_asked[cid] = now
        self._join_names[cid] = name
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton("✅ Cho phép", callback_data=f"join:y:{cid}"),
              InlineKeyboardButton("❌ Không", callback_data=f"join:n:{cid}")]]
        )
        for admin in admins:
            try:
                await self.app.bot.send_message(
                    admin, f"👤 {name} (mã {cid}) muốn dùng bot hóa đơn. Cho phép không?", reply_markup=keyboard
                )
            except Exception:
                log.warning("Không gửi được yêu cầu duyệt cho %s", admin, exc_info=True)
        await update.effective_message.reply_text("Đã gửi yêu cầu tới chủ nhà thuốc. Khi được duyệt bot sẽ báo nhé.")

    async def on_join_decision(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        await query.answer()
        if not self.is_allowed(update.effective_chat.id):
            return
        try:
            _, decision, target_text = query.data.split(":", 2)
            target = int(target_text)
        except ValueError:
            return
        name = self._join_names.pop(target, None) or str(target)
        if decision == "y":
            self.store.add_chat(target, name)
            await query.edit_message_text(f"✅ Đã cho phép {name} dùng bot.")
            await self.app.bot.send_message(target, "✅ Đã được cho phép dùng bot.\n\n" + HUONG_DAN)
        else:
            await query.edit_message_text(f"Đã từ chối {name}.")
            await self.app.bot.send_message(target, "Yêu cầu dùng bot chưa được chấp nhận.")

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

    @staticmethod
    def _command_argument(update: Update) -> str:
        """Phần sau lệnh, giữ nguyên khoảng trắng bên trong (mật khẩu có thể có dấu cách)."""
        parts = (update.effective_message.text or "").split(maxsplit=1)
        return parts[1].strip() if len(parts) > 1 else ""

    async def _delete_quietly(self, update: Update) -> bool:
        try:
            await update.effective_message.delete()
            return True
        except Exception:
            return False

    async def cmd_password(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        cid = update.effective_chat.id
        if not self.is_allowed(cid):
            return await self._deny(update)
        password = self._command_argument(update)
        deleted = await self._delete_quietly(update)
        if not password:
            await self.app.bot.send_message(cid, "Gõ: /matkhau <mật khẩu cổng thuế>\nBot lưu vào máy tính nhà thuốc rồi xóa tin nhắn.")
            return
        set_secret("gdt_password", password)
        self.pipeline.gdt.clear_login_block()
        self.pipeline.gdt.forget_token()
        note = "Tin nhắn chứa mật khẩu đã được xóa." if deleted else "⚠️ Không xóa được tin nhắn chứa mật khẩu, hãy tự xóa."
        await self.app.bot.send_message(cid, f"🔐 Đã lưu mật khẩu cổng thuế vào máy tính nhà thuốc. {note}")

    async def cmd_api_key(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        cid = update.effective_chat.id
        if not self.is_allowed(cid):
            return await self._deny(update)
        key = self._command_argument(update)
        deleted = await self._delete_quietly(update)
        if not key:
            await self.app.bot.send_message(cid, "Gõ: /khoaapi <khóa API Claude> (để đọc ảnh chụp hóa đơn)")
            return
        set_secret("anthropic_api_key", key)
        self.pipeline.vision.api_key = key
        note = "" if deleted else " ⚠️ Không xóa được tin nhắn chứa khóa, hãy tự xóa."
        await self.app.bot.send_message(cid, "📷 Đã lưu khóa API, giờ bot đọc được ảnh chụp hóa đơn." + note)

    async def cmd_mst(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        cid = update.effective_chat.id
        if not self.is_allowed(cid):
            return await self._deny(update)
        mst = normalize_mst(self._command_argument(update))
        if not mst:
            await update.effective_message.reply_text(f"MST hiện tại: {self.cfg.tax_code or 'chưa có'}\nĐổi: /mst <MST 10 hoặc 12 số>")
            return
        set_tax_code(config_path(self.cfg.app_dir), mst)
        self.cfg.tax_code = mst
        self.pipeline.gdt.username = mst
        self.pipeline.gdt.forget_token()
        await update.effective_message.reply_text(f"✅ Đã đặt MST hộ kinh doanh: {mst}")

    async def cmd_check(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        cid = update.effective_chat.id
        if not self.is_allowed(cid):
            return await self._deny(update)
        gdt = self.pipeline.gdt
        lines = [f"🖥️ Máy {socket.gethostname()} · phiên bản {__version__}"]
        lines.append(f"MST: {self.cfg.tax_code or '❌ chưa có → /mst <số>'}")
        lines.append("Mật khẩu cổng thuế: " + ("✅ đã lưu" if gdt.has_password() else "❌ chưa có → /matkhau <mật khẩu>"))
        try:
            await gdt.get_captcha()
            lines.append("Kết nối cổng thuế: ✅")
        except Exception as exc:
            lines.append(f"Kết nối cổng thuế: ❌ {exc}")
        lines.append("Phiên cổng thuế: " + ("✅ đang đăng nhập" if gdt.has_valid_token() else "➖ chưa (sẽ hỏi captcha khi cần)"))
        lines.append("Đọc ảnh chụp: " + ("✅ có khóa API" if self.pipeline.vision.available else "➖ chưa có (tùy chọn: /khoaapi)"))
        lines.append("Tự nhập BEEC: " + ("✅ bật" if self.cfg.beec.enabled else "➖ tắt (mẹ nhập XML bằng tay)"))
        lines.append(f"Điện thoại dùng bot: {len(self.allowed_ids())} · việc đang chờ: {self.jobs.pending}")
        await update.effective_message.reply_text("\n".join(lines) + "\n\n" + HUONG_DAN_QUAN_TRI)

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
