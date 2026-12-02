"""Đọc và kiểm tra file XML hóa đơn điện tử (định dạng theo TT78 / QĐ 1450).

Chỉ ĐỌC file XML gốc, không bao giờ sửa hay tạo XML hóa đơn.
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import date
from typing import Iterable, Optional
from xml.etree.ElementTree import Element

from defusedxml import ElementTree as SafeET

from .extract_text import fold
from .models import ExtractedInvoice, XmlInvoice, XmlItem, normalize_mst


class NotInvoiceXml(ValueError):
    pass


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _child(el: Optional[Element], name: str) -> Optional[Element]:
    if el is None:
        return None
    lname = name.lower()
    for c in el:
        if _local(c.tag).lower() == lname:
            return c
    return None


def _path(el: Optional[Element], path: str) -> Optional[Element]:
    for part in path.split("/"):
        el = _child(el, part)
        if el is None:
            return None
    return el


def _text(el: Optional[Element], path: str = "") -> Optional[str]:
    target = _path(el, path) if path else el
    if target is None or target.text is None:
        return None
    value = target.text.strip()
    return value or None


def _num(value: Optional[str]) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value.replace(",", ""))
    except ValueError:
        return None


def _int_amount(value: Optional[str]) -> Optional[int]:
    n = _num(value)
    return round(n) if n is not None else None


def _date(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", value)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", value)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    return None


def _iter_local(el: Element, name: str) -> Iterable[Element]:
    lname = name.lower()
    for node in el.iter():
        if _local(node.tag).lower() == lname:
            yield node


def _has_signature(el: Optional[Element]) -> bool:
    if el is None:
        return False
    return any(True for _ in _iter_local(el, "Signature"))


def _extra_fields(item: Element) -> dict:
    extras = {}
    ttkhac = _child(item, "TTKhac")
    if ttkhac is None:
        return extras
    for ttin in ttkhac:
        if _local(ttin.tag).lower() != "ttin":
            continue
        key = _text(ttin, "TTruong")
        val = _text(ttin, "DLieu")
        if key and val:
            extras[key] = val
    return extras


def _pick_extra(extras: dict, kind: str) -> Optional[str]:
    for key, val in extras.items():
        k = re.sub(r"[^a-z]", "", fold(key).lower())
        if kind == "lo" and (k in {"solo", "lo", "slo", "losx", "solosx", "lot", "lotno", "batch"} or k.startswith("solo")):
            return val
        if kind == "han" and (k.startswith("han") or k in {"hsd", "hd", "expdate", "expirydate", "expiry", "exp"}):
            return val
    return None


def find_invoice_root(root: Element) -> Element:
    if _local(root.tag).lower() == "hdon":
        return root
    for node in root.iter():
        if _local(node.tag).lower() == "hdon":
            return node
    raise NotInvoiceXml("File XML không có thẻ <HDon> — không phải hóa đơn điện tử.")


def parse_invoice_xml(data: bytes) -> XmlInvoice:
    try:
        root = SafeET.fromstring(data)
    except Exception as exc:  # defusedxml chặn XML độc hại, ParseError với file hỏng
        raise NotInvoiceXml(f"Không đọc được file XML: {exc}") from exc
    hdon = find_invoice_root(root)
    dl = _child(hdon, "DLHDon")
    if dl is None:
        raise NotInvoiceXml("File XML thiếu phần <DLHDon>.")
    tt = _child(dl, "TTChung")
    nd = _child(dl, "NDHDon")

    khmshdon_text = _text(tt, "KHMSHDon")
    shdon_text = _text(tt, "SHDon")
    items: list[XmlItem] = []
    ds = _path(nd, "DSHHDVu")
    if ds is not None:
        for it in ds:
            if _local(it.tag).lower() != "hhdvu":
                continue
            extras = _extra_fields(it)
            items.append(
                XmlItem(
                    stt=_text(it, "STT"),
                    ten=_text(it, "THHDVu") or "",
                    dvt=_text(it, "DVTinh"),
                    so_luong=_num(_text(it, "SLuong")),
                    don_gia=_num(_text(it, "DGia")),
                    thanh_tien=_num(_text(it, "ThTien")),
                    thue_suat=_text(it, "TSuat"),
                    so_lo=_text(it, "SLo") or _pick_extra(extras, "lo"),
                    han_dung=_text(it, "HanSD") or _pick_extra(extras, "han"),
                    khac=extras,
                )
            )

    dscks = _child(hdon, "DSCKS")
    return XmlInvoice(
        khmshdon=int(khmshdon_text) if khmshdon_text and khmshdon_text.isdigit() else None,
        khhdon=(_text(tt, "KHHDon") or "").upper() or None,
        shdon=int(shdon_text) if shdon_text and shdon_text.isdigit() else None,
        ngay_lap=_date(_text(tt, "NLap")),
        seller_mst=normalize_mst(_text(nd, "NBan/MST")) or _text(nd, "NBan/MST"),
        seller_name=_text(nd, "NBan/Ten"),
        buyer_mst=normalize_mst(_text(nd, "NMua/MST")) or _text(nd, "NMua/MST"),
        buyer_name=_text(nd, "NMua/Ten"),
        tong_truoc_thue=_int_amount(_text(nd, "TToan/TgTCThue")),
        tong_thue=_int_amount(_text(nd, "TToan/TgTThue")),
        tong_tien=_int_amount(_text(nd, "TToan/TgTTTBSo")),
        mccqt=_text(hdon, "MCCQT"),
        co_chu_ky_nguoi_ban=_has_signature(_child(dscks, "NBan")) if dscks is not None else _has_signature(dl),
        co_chu_ky_cqt=_has_signature(_child(dscks, "CQT")),
        items=items,
    )


def xml_from_zip(data: bytes) -> bytes:
    """Lấy file XML hóa đơn trong gói ZIP cổng thuế trả về (ưu tiên invoice.xml)."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = [n for n in zf.namelist() if n.lower().endswith(".xml")]
        if not names:
            raise NotInvoiceXml("Gói ZIP từ cổng thuế không có file XML.")
        names.sort(key=lambda n: (0 if n.lower().rsplit("/", 1)[-1] == "invoice.xml" else 1, n))
        for name in names:
            content = zf.read(name)
            try:
                parse_invoice_xml(content)
                return content
            except NotInvoiceXml:
                continue
    raise NotInvoiceXml("Gói ZIP từ cổng thuế không có XML hóa đơn hợp lệ.")


def looks_like_xml(data: bytes) -> bool:
    head = data[:400].lstrip(b"\xef\xbb\xbf \r\n\t")
    return head.startswith(b"<?xml") or head.startswith(b"<HDon") or b"<HDon" in data[:2000]


# ------------------------------------------------------------------ kiểm tra


def compare(extracted: Optional[ExtractedInvoice], x: XmlInvoice, my_mst: Optional[str]) -> tuple[list[str], list[str]]:
    """Đối chiếu XML với thông tin đọc từ PDF/ảnh. Trả (lỗi, cảnh báo)."""
    errors: list[str] = []
    warnings: list[str] = []

    if my_mst:
        if not x.buyer_mst:
            warnings.append("XML không ghi MST người mua — kiểm tra lại đây có phải hóa đơn của nhà thuốc không.")
        elif normalize_mst(x.buyer_mst) != normalize_mst(my_mst):
            errors.append(f"MST người mua trên XML ({x.buyer_mst}) KHÔNG phải MST của nhà thuốc.")

    if extracted is not None:
        if extracted.seller_mst and x.seller_mst and extracted.seller_mst != x.seller_mst:
            errors.append(f"MST người bán khác nhau: PDF {extracted.seller_mst}, XML {x.seller_mst}.")
        if extracted.khhdon and x.khhdon and extracted.khhdon != x.khhdon:
            errors.append(f"Ký hiệu khác nhau: PDF {extracted.khhdon}, XML {x.khhdon}.")
        if extracted.shdon is not None and x.shdon is not None and extracted.shdon != x.shdon:
            errors.append(f"Số hóa đơn khác nhau: PDF {extracted.shdon}, XML {x.shdon}.")
        if extracted.tong_tien and x.tong_tien and abs(extracted.tong_tien - x.tong_tien) > 1:
            warnings.append(
                f"Tổng tiền khác nhau: PDF {extracted.tong_tien:,}đ, XML {x.tong_tien:,}đ.".replace(",", ".")
            )
        if extracted.ma_cqt and x.mccqt and extracted.ma_cqt.upper() != x.mccqt.upper():
            warnings.append("Mã CQT trên PDF khác mã trong XML.")

    if x.khhdon and x.khhdon.startswith("C") and not x.mccqt:
        warnings.append("Hóa đơn có mã nhưng XML thiếu mã của cơ quan thuế (MCCQT).")
    if not x.co_chu_ky_nguoi_ban:
        warnings.append("XML không có chữ ký số của người bán.")
    return errors, warnings


def summary_line(x: XmlInvoice) -> str:
    total = f"{x.tong_tien:,}".replace(",", ".") + "đ" if x.tong_tien is not None else "?"
    so = f"{x.shdon:08d}" if x.shdon is not None else "?"
    ngay = x.ngay_lap.strftime("%d/%m/%Y") if x.ngay_lap else "?"
    return f"HĐ {x.khmshdon or ''}{x.khhdon or ''} số {so} ngày {ngay} – {x.seller_name or x.seller_mst} – {total} – {len(x.items)} mặt hàng"
