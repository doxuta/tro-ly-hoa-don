"""Luồng xử lý chính: PDF/ảnh/XML -> lấy XML gốc từ cổng thuế -> kiểm tra -> lưu -> (nhập BEEC)."""

from __future__ import annotations

import calendar
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Awaitable, Callable, Optional, Protocol

from . import gdt as gdtmod
from .config import Config
from .extract_text import extract_from_text, has_text_layer, pdf_embedded_xmls, pdf_first_page_png, pdf_text
from .gdt import GdtClient, GdtError, NoOriginalXml, SessionExpired, row_to_ref
from .models import ExtractedInvoice, InvoiceRef, XmlInvoice, normalize_mst
from .store import Store
from .vision import VisionExtractor, VisionUnavailable
from .xml_invoice import NotInvoiceXml, compare, looks_like_xml, parse_invoice_xml, xml_from_zip

log = logging.getLogger(__name__)

OK_STATUSES = ("ok", "canh_bao")


class LoginAborted(GdtError):
    """Không đăng nhập được vì chưa có ai gõ captcha / gõ sai nhiều lần."""


# Lỗi không nên "thử cách khác" (sẽ lại hỏi captcha hoặc vô ích)
_STOP_ERRORS = (
    LoginAborted,
    gdtmod.PortalBlocked,
    gdtmod.PortalUnavailable,
    gdtmod.LoginRejected,
    gdtmod.AccountLocked,
    gdtmod.LoginBlocked,
)


class CaptchaAsker(Protocol):
    async def ask(self, png: Optional[bytes], svg: str, attempt: int) -> Optional[str]:
        """Hỏi người dùng captcha. Trả chuỗi đã gõ, "" = đổi mã khác, None = bỏ qua."""


class BeecImporter(Protocol):
    async def import_xml(self, xml_path: Path) -> tuple[bool, str]: ...


@dataclass
class ProcessResult:
    ok: bool
    title: str
    lines: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    xml_path: Optional[Path] = None
    duplicate: bool = False
    beec_note: Optional[str] = None

    def text(self) -> str:
        parts = [self.title, *self.lines]
        parts += [f"❌ {e}" for e in self.errors]
        parts += [f"⚠️ {w}" for w in self.warnings]
        if self.beec_note:
            parts.append(self.beec_note)
        return "\n".join(parts)


@dataclass
class SyncReport:
    year: int
    month: int
    total: int = 0
    new: list[str] = field(default_factory=list)
    new_paths: list[Path] = field(default_factory=list)
    existing: int = 0
    no_xml: list[str] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)

    def text(self) -> str:
        lines = [
            f"📅 Tháng {self.month:02d}/{self.year}: cổng thuế có {self.total} hóa đơn mua vào.",
            f"✅ Mới tải về: {len(self.new)}",
            f"📁 Đã có từ trước: {self.existing}",
        ]
        if self.cancelled:
            lines.append(f"🚫 Đã bị hủy/thay thế (bỏ qua): {len(self.cancelled)}")
        if self.no_xml:
            lines.append(f"⚠️ Không có XML gốc trên cổng thuế ({len(self.no_xml)}) — cần xin nhà cung cấp:")
            lines += [f"   • {x}" for x in self.no_xml[:15]]
        if self.failed:
            lines.append(f"❌ Lỗi ({len(self.failed)}):")
            lines += [f"   • {x}" for x in self.failed[:15]]
        return "\n".join(lines)


# ------------------------------------------------------------------ tiện ích


def detect_kind(data: bytes, filename: str = "") -> Optional[str]:
    if data[:5] == b"%PDF-":
        return "pdf"
    if data[:2] == b"PK":
        return "zip"
    if looks_like_xml(data):
        return "xml"
    if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" or data[:6] in (b"GIF87a", b"GIF89a"):
        return "image"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image"
    if data[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftyphevc", b"ftypmsf1", b"ftypavif"):
        return "image"
    if data[:2] == b"BM" or data[:4] in (b"II*\x00", b"MM\x00*"):
        return "image"
    name = filename.lower()
    if name.endswith(".pdf"):
        return "pdf"
    if name.endswith(".xml"):
        return "xml"
    return None


def _image_ext(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftyphevc", b"ftypmsf1"):
        return ".heic"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ".jpg"


_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(text: str, limit: int = 60) -> str:
    text = _BAD_CHARS.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    return text[:limit].strip(" .") or "khong-ten"


def short_seller(name: Optional[str]) -> str:
    if not name:
        return "Nguoi ban"
    n = re.sub(r"(?i)^(công ty|cty)\s+(tnhh|cổ phần|cp)\s*(một thành viên|mtv)?\s*", "", name.strip())
    return safe_name(n or name, 40)


def money(v: Optional[int]) -> str:
    return (f"{v:,}".replace(",", ".") + "đ") if v is not None else "?"


def merge_extracted(primary: ExtractedInvoice, fallback: ExtractedInvoice) -> ExtractedInvoice:
    for name in primary.__dataclass_fields__:
        if getattr(primary, name) in (None, "") and getattr(fallback, name) not in (None, ""):
            setattr(primary, name, getattr(fallback, name))
    return primary


# ------------------------------------------------------------------ pipeline


class Pipeline:
    def __init__(
        self,
        cfg: Config,
        store: Store,
        gdt: GdtClient,
        vision: VisionExtractor,
        beec: Optional[BeecImporter] = None,
    ):
        self.cfg = cfg
        self.store = store
        self.gdt = gdt
        self.vision = vision
        self.beec = beec

    @property
    def my_mst(self) -> Optional[str]:
        return normalize_mst(self.cfg.tax_code)

    # ---------------- đăng nhập cổng thuế (captcha do người gõ)

    async def ensure_login(self, asker: Optional[CaptchaAsker]) -> None:
        async with self.gdt.login_lock:
            if self.gdt.has_valid_token():
                return
            # Kiểm tra trước khi bắt mẹ gõ captcha
            if not self.my_mst:
                raise LoginAborted("Chưa cài MST hộ kinh doanh (chạy thiet-lap.bat trên máy tính).")
            if not self.gdt.has_password():
                raise LoginAborted("Chưa lưu mật khẩu cổng thuế (chạy thiet-lap.bat trên máy tính).")
            self.gdt.check_login_allowed()
            if asker is None:
                raise LoginAborted("Cần đăng nhập cổng thuế nhưng không có ai để nhập captcha.")
            attempts = 0
            refreshes = 0
            while True:
                captcha = await self.gdt.get_captcha()
                answer = await asker.ask(captcha.png(), captcha.svg, attempts + 1)
                if answer is None:
                    raise LoginAborted("Chưa nhập mã captcha nên chưa đăng nhập được cổng thuế.")
                if answer.strip() == "":
                    refreshes += 1
                    if refreshes > 6:
                        raise LoginAborted("Đổi mã captcha quá nhiều lần, thử lại sau nhé.")
                    continue
                attempts += 1
                try:
                    await self.gdt.login(captcha, answer)
                    return
                except gdtmod.CaptchaWrong:
                    if attempts >= 3:
                        raise LoginAborted("Nhập sai captcha 3 lần. Gửi lại hóa đơn để thử lại nhé.")

    async def _call(self, fn: Callable[[], Awaitable], asker: Optional[CaptchaAsker]):
        await self.ensure_login(asker)
        try:
            return await fn()
        except SessionExpired:
            self.gdt.forget_token()
            await self.ensure_login(asker)
            return await fn()

    # ---------------- đọc file

    async def read_invoice_file(self, data: bytes, kind: str) -> ExtractedInvoice:
        if kind == "pdf":
            text = pdf_text(data)
            if has_text_layer(text):
                inv = extract_from_text(text)
                if inv.ref() is None and self.vision.available:
                    try:
                        inv = merge_extracted(inv, await self.vision.extract(pdf_first_page_png(data)))
                    except Exception:
                        log.warning("AI đọc PDF không thành công", exc_info=True)
                return inv
            if not self.vision.available:
                raise VisionUnavailable(
                    "File PDF này là bản scan (không có chữ), cần AI đọc ảnh nhưng chưa cài khóa API. "
                    "Mẹ xin nhà cung cấp file PDF gốc hoặc file XML nhé."
                )
            return await self.vision.extract(pdf_first_page_png(data))
        if kind == "image":
            return await self.vision.extract(data)
        raise ValueError(kind)

    # ---------------- xử lý 1 file

    async def process(
        self, data: bytes, filename: str, origin: str, asker: Optional[CaptchaAsker]
    ) -> ProcessResult:
        kind = detect_kind(data, filename)
        if kind is None:
            return ProcessResult(False, "❓ Không nhận ra loại file.", ["Gửi giúp file PDF, ảnh chụp hoặc file XML hóa đơn."])

        if kind in ("xml", "zip"):
            try:
                xml = xml_from_zip(data) if kind == "zip" else data
                x = parse_invoice_xml(xml)
            except (NotInvoiceXml, Exception) as exc:  # zip hỏng cũng rơi vào đây
                return ProcessResult(False, "❌ File không phải XML hóa đơn điện tử.", [str(exc)])
            errors, warnings = compare(None, x, self.my_mst)
            return await self._finalize(x, xml, None, data, kind, origin, errors, warnings, asker=asker)

        try:
            ex = await self.read_invoice_file(data, kind)
        except Exception as exc:
            any_embedded = self._embedded_invoice(data, None) if kind == "pdf" else None
            if any_embedded is not None:
                return await self._use_embedded(any_embedded, ExtractedInvoice(), data, origin, asker, note=None)
            if isinstance(exc, VisionUnavailable):
                return ProcessResult(False, "📷 Chưa đọc được file này.", [str(exc)])
            log.exception("Lỗi đọc file %s", filename)
            return ProcessResult(False, "❌ Không đọc được nội dung hóa đơn.", [str(exc)])

        hint = self._manual_hint(ex)
        if kind == "pdf" and ex.buyer_mst and self.my_mst and ex.buyer_mst != self.my_mst:
            return ProcessResult(
                False,
                "⛔ Hóa đơn này không xuất cho nhà thuốc.",
                [f"MST người mua trên hóa đơn: {ex.buyer_mst} (không phải MST đã cài đặt)."],
            )

        ref = ex.ref()
        if ref is not None:
            dup = self._duplicate(ref)
            if dup:
                return dup

        # XML nhà cung cấp đính kèm sẵn trong PDF (nếu có) — dùng khi cổng thuế không có bản gốc
        embedded = self._embedded_invoice(data, ref) if kind == "pdf" else None
        if embedded is not None and embedded[1].khhdon and embedded[1].khhdon.startswith("K"):
            # Hóa đơn KHÔNG mã: cổng thuế không có XML gốc -> dùng luôn file đính kèm, khỏi đăng nhập
            return await self._use_embedded(embedded, ex, data, origin, asker, note=None)

        try:
            if ref is None:
                if ex.seller_mst and ex.shdon is not None and ex.ngay_lap:
                    row = await self._call(
                        lambda: self.gdt.find_purchase(ex.seller_mst, ex.shdon, ex.ngay_lap, ex.tong_tien), asker
                    )
                    ref = row_to_ref(row) if row else None
                if ref is None:
                    if embedded is not None:
                        return await self._use_embedded(embedded, ex, data, origin, asker, note="không tìm thấy trên cổng thuế")
                    miss = ", ".join(ex.missing()) or "thông tin hóa đơn"
                    return ProcessResult(False, "❓ Chưa đọc đủ thông tin để tìm hóa đơn.", [f"Thiếu: {miss}.", *hint])
                dup = self._duplicate(ref)
                if dup:
                    return dup

            try:
                xml = await self._call(lambda: self.gdt.export_xml(ref), asker)
            except (NoOriginalXml, *_STOP_ERRORS):
                raise
            except GdtError as first_error:
                # Có thể đọc sai ký hiệu (ảnh mờ) -> tìm theo MST người bán + số + ngày
                if not (ex.seller_mst and ex.shdon is not None and ex.ngay_lap):
                    raise
                row = await self._call(
                    lambda: self.gdt.find_purchase(ex.seller_mst, ex.shdon, ex.ngay_lap, ex.tong_tien), asker
                )
                better = row_to_ref(row) if row else None
                if better is None or better == ref:
                    raise first_error
                ref = better
                xml = await self._call(lambda: self.gdt.export_xml(ref), asker)
        except NoOriginalXml:
            if embedded is not None:
                return await self._use_embedded(embedded, ex, data, origin, asker, note="cổng thuế không có bản gốc")
            return ProcessResult(
                False,
                "⚠️ Cổng thuế không có XML gốc của hóa đơn này.",
                [
                    f"{ref.label() if ref else ''}",
                    "Thường là hóa đơn không có mã hoặc từ máy tính tiền. Mẹ xin nhà cung cấp gửi file XML nhé.",
                    *hint,
                ],
            )
        except GdtError as exc:
            if embedded is not None and not isinstance(exc, LoginAborted):
                return await self._use_embedded(embedded, ex, data, origin, asker, note=str(exc))
            return ProcessResult(False, "❌ Chưa lấy được XML từ cổng thuế.", [str(exc), *hint])

        try:
            x = parse_invoice_xml(xml)
        except NotInvoiceXml as exc:
            return ProcessResult(False, "❌ Cổng thuế trả về file không đọc được.", [str(exc)])
        errors, warnings = compare(ex, x, self.my_mst)
        return await self._finalize(x, xml, ex, data, kind, origin, errors, warnings, asker=asker)

    def _embedded_invoice(self, pdf: bytes, ref: Optional[InvoiceRef]) -> Optional[tuple[bytes, XmlInvoice]]:
        try:
            candidates = pdf_embedded_xmls(pdf)
        except Exception:
            return None
        parsed = []
        for xml in candidates:
            try:
                parsed.append((xml, parse_invoice_xml(xml)))
            except NotInvoiceXml:
                continue
        if not parsed:
            return None
        if ref is not None:
            for item in parsed:
                if item[1].ref() == ref:
                    return item
            return None  # XML đính kèm không phải hóa đơn này -> bỏ qua
        return parsed[0]

    async def _use_embedded(
        self,
        embedded: tuple[bytes, XmlInvoice],
        ex: ExtractedInvoice,
        pdf: bytes,
        origin: str,
        asker: Optional[CaptchaAsker],
        note: Optional[str],
    ) -> ProcessResult:
        xml, x = embedded
        errors, warnings = compare(ex, x, self.my_mst)
        msg = "XML lấy từ file đính kèm trong PDF của nhà cung cấp"
        warnings.insert(0, f"{msg} ({note})." if note else f"{msg}.")
        return await self._finalize(x, xml, ex, pdf, "pdf", origin, errors, warnings, asker=asker, check_status=False)

    def _manual_hint(self, ex: ExtractedInvoice) -> list[str]:
        if ex.link_tra_cuu and ex.ma_tra_cuu:
            return [f"Có thể tải tay XML tại {ex.link_tra_cuu} với mã tra cứu {ex.ma_tra_cuu}."]
        if ex.ma_tra_cuu:
            return [f"Mã tra cứu trên hóa đơn: {ex.ma_tra_cuu}."]
        return []

    def _duplicate(self, ref: InvoiceRef) -> Optional[ProcessResult]:
        rec = self.store.get_invoice(ref.key)
        if rec and rec.status in OK_STATUSES and rec.xml_path and Path(rec.xml_path).exists():
            lines = [ref.label(), f"File: {rec.xml_path}"]
            if rec.beec_status == "da_nhap":
                lines.append("Hóa đơn này đã được nhập vào BEEC rồi.")
            return ProcessResult(True, "📁 Hóa đơn này đã lấy XML từ trước.", lines, xml_path=Path(rec.xml_path), duplicate=True)
        return None

    async def _status_warnings(self, x: XmlInvoice, asker: Optional[CaptchaAsker]) -> tuple[list[str], list[str]]:
        """Xem trạng thái hóa đơn trên cổng thuế (bị hủy/thay thế?). Không bắt buộc."""
        ref = x.ref()
        if ref is None or x.ngay_lap is None or not self.gdt.has_valid_token():
            return [], []
        try:
            rows = await self.gdt.list_purchases(x.ngay_lap, x.ngay_lap)  # không hỏi captcha lại cho việc phụ này
        except Exception:
            log.info("Không kiểm tra được trạng thái hóa đơn", exc_info=True)
            return [], []
        for row in rows:
            if row_to_ref(row) == ref:
                try:
                    tthai = int(row.get("tthai") or 0)
                except (TypeError, ValueError):
                    return [], []
                text = gdtmod.TTHAI_TEXT.get(tthai)
                if tthai in (4, 6):
                    return [f"Trạng thái trên cổng thuế: {text} — KHÔNG nhập vào BEEC."], []
                if tthai in (2, 3, 5):
                    return [], [f"Trạng thái trên cổng thuế: {text}."]
                return [], []
        return [], []

    async def _finalize(
        self,
        x: XmlInvoice,
        xml: bytes,
        ex: Optional[ExtractedInvoice],
        source: bytes,
        kind: str,
        origin: str,
        errors: list[str],
        warnings: list[str],
        asker: Optional[CaptchaAsker],
        import_beec: bool = True,
        check_status: bool = True,
    ) -> ProcessResult:
        ref = x.ref()
        if ref is None:
            return ProcessResult(False, "❌ XML thiếu MST người bán / ký hiệu / số hóa đơn.", errors=errors)

        if check_status and kind not in ("xml", "zip"):
            more_err, more_warn = await self._status_warnings(x, asker)
            errors += more_err
            warnings += more_warn

        ngay = x.ngay_lap or date.today()
        stem = safe_name(f"{ngay:%Y-%m-%d} - {short_seller(x.seller_name)} - {ref.ky_hieu} - {ref.shdon:08d}", 120)
        month_dir = self.cfg.output_dir / f"{ngay:%Y-%m}"
        target_dir = month_dir if not errors else self.cfg.output_dir / "Cần xem lại"
        target_dir.mkdir(parents=True, exist_ok=True)
        xml_path = target_dir / f"{stem}.xml"
        xml_path.write_bytes(xml)  # ghi NGUYÊN VĂN file từ cổng thuế/nhà cung cấp, không sửa
        source_path = None
        if kind in ("pdf", "image"):
            ext = ".pdf" if kind == "pdf" else _image_ext(source)
            src_dir = target_dir / "Bản PDF - ảnh"
            src_dir.mkdir(exist_ok=True)
            source_path = src_dir / f"{stem}{ext}"
            source_path.write_bytes(source)

        result = ProcessResult(
            ok=not errors,
            title="✅ Đã lấy được XML gốc" if not errors else "⚠️ Đã lấy XML nhưng có điểm KHÔNG KHỚP",
            lines=[
                f"{ref.ky_hieu} số {ref.shdon:08d} ngày {ngay:%d/%m/%Y}",
                f"{x.seller_name or x.seller_mst}",
                f"Tổng tiền: {money(x.tong_tien)} – {len(x.items)} mặt hàng",
            ],
            errors=errors,
            warnings=warnings,
            xml_path=xml_path,
        )

        beec_status, beec_note = "", ""
        if self.beec and import_beec:
            if errors:
                beec_status, beec_note = "bo_qua", "BEEC: chưa nhập vì có điểm không khớp, cần xem lại."
            else:
                try:
                    ok, note = await self.beec.import_xml(xml_path)
                except Exception as exc:  # không để lỗi BEEC làm hỏng cả luồng
                    log.exception("Lỗi khi nhập BEEC")
                    ok, note = False, str(exc)
                beec_status = "da_nhap" if ok else "loi"
                beec_note = ("🏪 Đã nhập vào BEEC." if ok else f"🏪 Chưa nhập được vào BEEC: {note}")
            result.beec_note = beec_note
        elif not errors:
            result.lines.append("➡️ Mở BEEC và nhập file XML này.")

        self.store.upsert_invoice(
            key=ref.key,
            nbmst=ref.nbmst,
            khmshdon=ref.khmshdon,
            khhdon=ref.khhdon,
            shdon=ref.shdon,
            seller_name=x.seller_name,
            ngay_lap=x.ngay_lap.isoformat() if x.ngay_lap else None,
            tong_tien=x.tong_tien,
            status="loi" if errors else ("canh_bao" if warnings else "ok"),
            xml_path=str(xml_path),
            source_path=str(source_path) if source_path else None,
            origin=origin,
            notes="\n".join(errors + warnings) or None,
            beec_status=beec_status or None,
            beec_note=beec_note or None,
        )
        log.info("Đã lưu %s -> %s", ref.key, xml_path)
        return result

    # ---------------- đồng bộ cả tháng

    async def sync_month(self, year: int, month: int, asker: Optional[CaptchaAsker]) -> SyncReport:
        report = SyncReport(year, month)
        first = date(year, month, 1)
        last = date(year, month, calendar.monthrange(year, month)[1])
        last = min(last, date.today())
        rows = await self._call(lambda: self.gdt.list_purchases(first, last), asker)
        report.total = len(rows)
        for row in rows:
            ref = row_to_ref(row)
            if ref is None:
                continue
            label = f"{row.get('nbten') or ref.nbmst} – {ref.ky_hieu} số {ref.shdon}"
            rec = self.store.get_invoice(ref.key)
            if rec and rec.status in OK_STATUSES and rec.xml_path and Path(rec.xml_path).exists():
                report.existing += 1
                continue
            try:
                tthai = int(row.get("tthai") or 0)
            except (TypeError, ValueError):
                tthai = 0
            if tthai in (4, 6):
                report.cancelled.append(label)
                continue
            ttxly = row.get("ttxly")
            if ttxly not in (None, "", 5, "5"):
                report.no_xml.append(label)
                continue
            try:
                xml = await self._call(lambda: self.gdt.export_xml(ref), asker)
                x = parse_invoice_xml(xml)
            except NoOriginalXml:
                report.no_xml.append(label)
                continue
            except (gdtmod.PortalBlocked, gdtmod.LoginRejected, gdtmod.AccountLocked, gdtmod.LoginBlocked):
                raise
            except (GdtError, NotInvoiceXml) as exc:
                report.failed.append(f"{label}: {exc}")
                continue
            errors, warnings = compare(None, x, self.my_mst)
            res = await self._finalize(
                x, xml, None, b"", "xml", "dong-bo", errors, warnings, asker=asker,
                import_beec=self.cfg.beec.import_on_sync,
            )
            report.new.append(label)
            if res.xml_path:
                report.new_paths.append(res.xml_path)
        return report
