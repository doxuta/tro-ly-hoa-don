"""Đọc các thông tin định danh từ chữ của bản thể hiện hóa đơn (PDF có lớp chữ).

Mẫu hóa đơn của mỗi nhà cung cấp phần mềm khác nhau, nên các biểu thức ở đây
được viết "lỏng": chịu được chữ có/không dấu, chữ dính liền, số MST tách từng ô.
"""

from __future__ import annotations

import io
import re
import unicodedata
from datetime import date
from typing import Optional

from .models import ExtractedInvoice, normalize_mst

# Văn bản ít hơn ngưỡng này coi như PDF scan (không có lớp chữ) -> cần AI đọc ảnh.
MIN_TEXT_CHARS = 80


def fold(text: str) -> str:
    """Bỏ dấu tiếng Việt, giữ nguyên hoa/thường và số dòng (để so khớp nhãn)."""
    text = unicodedata.normalize("NFD", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    text = text.replace("đ", "d").replace("Đ", "D")
    return unicodedata.normalize("NFC", text)


def pdf_text(data: bytes) -> str:
    """Lấy chữ của tất cả các trang PDF."""
    import pdfplumber

    parts = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            parts.append(page.extract_text() or "")
    return "\n".join(parts)


def pdf_first_page_png(data: bytes, scale: float = 2.5) -> bytes:
    """Vẽ trang 1 của PDF thành ảnh PNG (dùng cho PDF scan)."""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(data)
    try:
        page = doc[0]
        image = page.render(scale=scale).to_pil()
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        doc.close()


def pdf_embedded_xmls(data: bytes) -> list[bytes]:
    """Một số nhà cung cấp đính kèm sẵn file XML bên trong PDF — lấy ra nếu có."""
    import pypdfium2 as pdfium

    found: list[bytes] = []
    try:
        doc = pdfium.PdfDocument(data)
    except Exception:
        return found
    try:
        for i in range(doc.count_attachments()):
            try:
                att = doc.get_attachment(i)
                if att.get_name().lower().endswith(".xml"):
                    found.append(bytes(att.get_data()))
            except Exception:
                continue
    finally:
        doc.close()
    return found


# ---------------------------------------------------------------- biểu thức

_I = re.IGNORECASE
_SEP = r"\s*(?:\([^)\n]{0,30}\))?\s*[:：]?\s*"  # nhãn có thể kèm "(Tax code)" rồi dấu ':'

_MST_LABEL = re.compile(r"(?:ma\s*so\s*thue|\bmst\b|tax\s*code)" + _SEP, _I)
# MST viết liền (ưu tiên) hoặc tách từng ô "0 4 0 1 6 0 3 3 0 1"
_MST_VALUES = (
    re.compile(r"(\d{12}|\d{10}(?:\s*[-–]\s*\d{3})?)(?!\d)"),
    re.compile(r"(\d(?:[ .]\d){11})(?![ .]?\d)"),
    re.compile(r"(\d(?:[ .]\d){9}(?:\s*[-–]\s*\d(?:[ .]?\d){2})?)(?![ .]?\d)"),
)
_SOFTWARE_LINE = re.compile(r"phat\s*hanh\s*boi|cung\s*cap\s*boi|giai\s*phap|phan\s*mem|to\s*chuc\s*(?:truyen\s*nhan|cung\s*cap)", _I)
_BUYER_MARK = re.compile(r"nguoi\s*mua|don\s*vi\s*mua|\bbuyer\b|\bcustomer\b", _I)

_KYHIEU_FULL = re.compile(r"(?i:ky\s*hieu)" + _SEP + r"([1-9])\s*([CK]\d{2}[A-Z][A-Z0-9]{2})(?![A-Z0-9])")
_KYHIEU_ONLY = re.compile(r"(?i:ky\s*hieu)" + _SEP + r"([CK]\d{2}[A-Z][A-Z0-9]{2})(?![A-Z0-9])")
_MAUSO = re.compile(r"(?i:mau\s*so|form)" + _SEP + r"0?([1-9])(?![0-9A-Z/])")
_KYHIEU_ANY = re.compile(r"(?<![A-Z0-9])([1-6])([CK]\d{2}[TDLMNBGHKRXAE][A-Z0-9]{2})(?![A-Z0-9])")

_SO_HD = re.compile(
    r"(?<![A-Za-z])so\s*(?:hoa\s*don)?\s*(?:\((?:invoice\s*)?no\.?\))?\s*[:：]\s*(\d{1,8})(?!\d)", _I
)
_NO_HD = re.compile(r"(?<![A-Za-z])(?:invoice\s*)?no\.?\s*[:：]\s*(\d{1,8})(?!\d)", _I)

_P = r"\s*(?:\([^)\n]{0,12}\))?\s*"  # "(Date)", "(month)"...
_NGAY_CHU = re.compile(r"ngay" + _P + r"(\d{1,2})\s*thang" + _P + r"(\d{1,2})\s*nam" + _P + r"(\d{4})", _I)
_NGAY_SO = re.compile(r"(?<!ky\s)(?<!ky)ngay[^\d\n]{0,25}?(\d{1,2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{4})", _I)

_MA_CQT = re.compile(r"ma\s*(?:cua\s*)?(?:co\s*quan\s*thue|cqt)" + _SEP + r"([0-9A-Z]{20,40})", _I)
_MA_TRA_CUU = re.compile(
    r"(?:ma\s*(?:so\s*)?(?:tra\s*cuu|bi\s*mat|nhan\s*hoa\s*don)(?:\s*hoa\s*don|\s*hd)?|lookup\s*code|search\s*key)"
    + _SEP
    + r"([A-Za-z0-9_\-]{4,64})",
    _I,
)
_URL = re.compile(r"https?://[A-Za-z0-9._~:/?#@!$&*+,;=%\-]+", _I)

_VN_NUMBER = re.compile(r"(?<![\d.,])\d{1,3}(?:\.\d{3})+(?:,\d{1,4})?(?![\d.,])")
_EN_NUMBER = re.compile(r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?:\.\d{1,4})?(?![\d.,])")
_PLAIN_NUMBER = re.compile(r"(?<![\d.,])\d{4,13}(?![\d.,])")

_COMPANY_WORDS = (
    "CONG TY", "CTY", "CHI NHANH", "DOANH NGHIEP", "HO KINH DOANH", "NHA THUOC",
    "TRUNG TAM", "HOP TAC XA", "HTX", "TAP DOAN", "LIEN DOANH", "COMPANY", "CO.,", "JSC",
)
_SELLER_NAME_LABEL = re.compile(
    r"(?:don\s*vi\s*ban(?:\s*hang)?|ten\s*(?:don\s*vi|nguoi)\s*ban(?:\s*hang)?|seller)" + _SEP + r"(.+)", _I
)

_PROVIDERS = (
    ("meinvoice", "MISA meInvoice"),
    ("viettel", "Viettel S-Invoice"),
    ("vnpt-invoice", "VNPT Invoice"),
    ("ehoadon.vn", "BKAV eHoadon"),
    ("easyinvoice", "EasyInvoice (Softdreams)"),
    ("einvoice.fast", "FAST e-Invoice"),
    ("minvoice", "M-Invoice"),
    ("misa", "MISA meInvoice"),
)


def parse_vn_amount(token: str) -> Optional[int]:
    """'1.234.567' -> 1234567; '27.619,00' -> 27619; '1,234,567.00' -> 1234567."""
    t = token.strip()
    try:
        if _VN_NUMBER.fullmatch(t):
            return round(float(t.replace(".", "").replace(",", ".")))
        if _EN_NUMBER.fullmatch(t):
            return round(float(t.replace(",", "")))
        if re.fullmatch(r"\d+(?:[.,]\d{1,2})?", t):
            return round(float(t.replace(",", ".")))
    except ValueError:
        return None
    return None


def _amounts_in(line: str) -> list[int]:
    found = [m.group(0) for m in _VN_NUMBER.finditer(line)]
    if not found:
        found = [m.group(0) for m in _EN_NUMBER.finditer(line)]
    if not found:
        found = [m.group(0) for m in _PLAIN_NUMBER.finditer(line)]
    values = [parse_vn_amount(f) for f in found]
    return [v for v in values if v is not None]


def _find_total(folded_lines: list[str]) -> Optional[int]:
    for pattern in (
        r"tong\s*cong",
        r"tong\s*(?:so\s*)?tien\s*thanh\s*toan|tong\s*thanh\s*toan|cong\s*tien\s*thanh\s*toan|total\s*(?:payment|amount)",
    ):
        best = None
        for line in folded_lines:
            if re.search(pattern, line, _I) and not re.search(r"bang\s*chu|in\s*words", line, _I):
                amounts = _amounts_in(line)
                if amounts:
                    best = max(amounts)  # dòng cuối cùng thắng, lấy số lớn nhất trên dòng
        if best:
            return best
    return None


def _find_seller_name(original_lines: list[str], folded_lines: list[str], first_mst_line: Optional[int]) -> Optional[str]:
    for orig, fl in zip(original_lines, folded_lines):
        m = _SELLER_NAME_LABEL.search(fl)
        if m:
            start = m.start(1)
            value = orig[start:].strip(" :")
            if value:
                return value
    limit = first_mst_line if first_mst_line is not None else min(6, len(original_lines))
    for orig, fl in zip(original_lines[: limit + 1], folded_lines[: limit + 1]):
        upper = fl.upper()
        if any(word in upper for word in _COMPANY_WORDS) and "HOA DON" not in upper:
            return orig.strip()
    return None


def extract_from_text(text: str) -> ExtractedInvoice:
    """Trích các trường từ chữ của bản thể hiện hóa đơn."""
    text = unicodedata.normalize("NFC", text)
    folded = fold(text)
    original_lines = text.splitlines()
    folded_lines = folded.splitlines()
    inv = ExtractedInvoice(nguon="pdf")

    # --- MST người bán / người mua
    buyer_at = None
    for m in _BUYER_MARK.finditer(folded):
        buyer_at = m.start()
        break
    msts: list[tuple[int, str]] = []
    for label in _MST_LABEL.finditer(folded):
        value = None
        for pattern in _MST_VALUES:
            vm = pattern.match(folded, label.end())
            if vm:
                value = normalize_mst(re.sub(r"\s*[-–]\s*", "-", vm.group(1)))
                if value:
                    break
        line_start = folded.rfind("\n", 0, label.start()) + 1
        line_end = folded.find("\n", label.start())
        line = folded[line_start: line_end if line_end != -1 else len(folded)].lower()
        if value and not _SOFTWARE_LINE.search(line):
            msts.append((label.start(), value))
    if msts:
        if buyer_at is not None:
            before = [v for pos, v in msts if pos < buyer_at]
            after = [v for pos, v in msts if pos > buyer_at]
            inv.seller_mst = before[0] if before else None
            inv.buyer_mst = after[0] if after else None
            if inv.seller_mst is None and not before and len(after) >= 2:
                inv.seller_mst = None  # không đoán khi bố cục lạ
        else:
            inv.seller_mst = msts[0][1]
            inv.buyer_mst = msts[1][1] if len(msts) > 1 else None

    # --- Ký hiệu mẫu số + ký hiệu
    m = _KYHIEU_FULL.search(folded)
    if m:
        inv.khmshdon, inv.khhdon = int(m.group(1)), m.group(2)
    else:
        m = _KYHIEU_ONLY.search(folded)
        if m:
            inv.khhdon = m.group(1)
            ms = _MAUSO.search(folded)
            if ms:
                inv.khmshdon = int(ms.group(1))
        else:
            m = _KYHIEU_ANY.search(folded)
            if m:
                inv.khmshdon, inv.khhdon = int(m.group(1)), m.group(2)
    if inv.khhdon and inv.khmshdon is None:
        title = folded.upper()
        inv.khmshdon = 2 if "HOA DON BAN HANG" in title and "GIA TRI GIA TANG" not in title else 1

    # --- Số hóa đơn (bỏ qua "Mẫu số: 1")
    for pattern in (_SO_HD, _NO_HD):
        for sm in pattern.finditer(folded):
            prefix = folded[max(0, sm.start() - 6): sm.start()].lower()
            if "mau" in prefix:
                continue
            inv.shdon = int(sm.group(1))
            break
        if inv.shdon is not None:
            break

    # --- Ngày lập
    dm = _NGAY_CHU.search(folded) or _NGAY_SO.search(folded)
    if dm:
        try:
            inv.ngay_lap = date(int(dm.group(3)), int(dm.group(2)), int(dm.group(1)))
        except ValueError:
            inv.ngay_lap = None

    # --- Mã CQT, mã tra cứu, link tra cứu
    cm = _MA_CQT.search(folded)
    if cm:
        inv.ma_cqt = cm.group(1).upper()
    tm = _MA_TRA_CUU.search(folded)
    if tm:
        inv.ma_tra_cuu = tm.group(1)
    urls = [u.rstrip(".,;)-") for u in _URL.findall(text)]
    for u in urls:
        if re.search(r"tra-?cuu|tracuu|lookup|search|invoice", fold(u), _I):
            inv.link_tra_cuu = u
            break
    if inv.link_tra_cuu is None and urls:
        inv.link_tra_cuu = urls[0]

    # --- Tổng tiền thanh toán
    inv.tong_tien = _find_total(folded_lines)

    # --- Tên người bán
    first_mst_line = None
    if msts:
        first_mst_line = folded[: msts[0][0]].count("\n")
    inv.seller_name = _find_seller_name(original_lines, folded_lines, first_mst_line)

    # --- Phần mềm phát hành
    low = folded.lower()
    for needle, name in _PROVIDERS:
        if needle in low:
            inv.phan_mem_hddt = name
            break

    return inv


def has_text_layer(text: str) -> bool:
    return len(re.sub(r"\s", "", text)) >= MIN_TEXT_CHARS
