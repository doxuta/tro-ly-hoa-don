"""Kiểu dữ liệu dùng chung."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

# MST: 10 số, 10 số + "-" + 3 số (chi nhánh), hoặc 12 số (cá nhân / hộ kinh doanh dùng số CCCD)
MST_PATTERN = re.compile(r"^(\d{10}(-\d{3})?|\d{12})$")
# Ký hiệu hóa đơn theo TT78: C/K + 2 số năm + 1 chữ loại + 2 ký tự người bán tự đặt. VD: C26TYY
KHHDON_PATTERN = re.compile(r"^[CK]\d{2}[A-Z][A-Z0-9]{2}$")


def normalize_mst(value: Optional[str]) -> Optional[str]:
    """Bỏ khoảng trắng/dấu chấm trong MST; trả None nếu không hợp lệ."""
    if not value:
        return None
    v = re.sub(r"[\s.]", "", str(value))
    v = v.replace("–", "-").replace("—", "-")
    return v if MST_PATTERN.match(v) else None


def split_ky_hieu(value: Optional[str]) -> tuple[Optional[int], Optional[str]]:
    """'1C26TYY' -> (1, 'C26TYY'); 'C26TYY' -> (None, 'C26TYY')."""
    if not value:
        return None, None
    v = re.sub(r"\s", "", str(value)).upper()
    m = re.fullmatch(r"([1-9])?([CK]\d{2}[A-Z][A-Z0-9]{2})", v)
    if not m:
        return None, None
    return (int(m.group(1)) if m.group(1) else None), m.group(2)


@dataclass(frozen=True)
class InvoiceRef:
    """4 thông tin định danh một hóa đơn trên cổng thuế."""

    nbmst: str  # MST người bán
    khmshdon: int  # ký hiệu mẫu số: 1 = HĐ GTGT, 2 = HĐ bán hàng, ...
    khhdon: str  # ký hiệu 6 ký tự, VD C26TYY
    shdon: int  # số hóa đơn

    @property
    def key(self) -> str:
        return f"{self.nbmst}|{self.khmshdon}|{self.khhdon}|{self.shdon}"

    @property
    def ky_hieu(self) -> str:
        return f"{self.khmshdon}{self.khhdon}"

    @property
    def is_cash_register(self) -> bool:
        """Hóa đơn khởi tạo từ máy tính tiền (ký tự thứ 4 của ký hiệu là M)."""
        return len(self.khhdon) >= 4 and self.khhdon[3] == "M"

    @property
    def family(self) -> str:
        return "sco-query" if self.is_cash_register else "query"

    def label(self) -> str:
        return f"HĐ {self.ky_hieu} số {self.shdon:08d} (MST bán {self.nbmst})"


@dataclass
class ExtractedInvoice:
    """Thông tin đọc được từ PDF hoặc ảnh chụp (bản thể hiện)."""

    seller_mst: Optional[str] = None
    seller_name: Optional[str] = None
    buyer_mst: Optional[str] = None
    khmshdon: Optional[int] = None
    khhdon: Optional[str] = None
    shdon: Optional[int] = None
    ngay_lap: Optional[date] = None
    ma_cqt: Optional[str] = None
    ma_tra_cuu: Optional[str] = None
    link_tra_cuu: Optional[str] = None
    tong_tien: Optional[int] = None
    phan_mem_hddt: Optional[str] = None  # phần mềm phát hành: MISA meInvoice, Viettel, VNPT...
    nguon: str = ""  # "pdf" | "anh" (AI đọc ảnh)

    def ref(self) -> Optional[InvoiceRef]:
        if self.seller_mst and self.khhdon and self.shdon is not None:
            return InvoiceRef(self.seller_mst, self.khmshdon or 1, self.khhdon, self.shdon)
        return None

    def missing(self) -> list[str]:
        names = []
        if not self.seller_mst:
            names.append("MST người bán")
        if not self.khhdon:
            names.append("ký hiệu")
        if self.shdon is None:
            names.append("số hóa đơn")
        return names


@dataclass
class XmlItem:
    stt: Optional[str]
    ten: str
    dvt: Optional[str]
    so_luong: Optional[float]
    don_gia: Optional[float]
    thanh_tien: Optional[float]
    thue_suat: Optional[str]
    so_lo: Optional[str] = None
    han_dung: Optional[str] = None
    khac: dict = field(default_factory=dict)


@dataclass
class XmlInvoice:
    """Nội dung chính của file XML hóa đơn gốc."""

    khmshdon: Optional[int]
    khhdon: Optional[str]
    shdon: Optional[int]
    ngay_lap: Optional[date]
    seller_mst: Optional[str]
    seller_name: Optional[str]
    buyer_mst: Optional[str]
    buyer_name: Optional[str]
    tong_truoc_thue: Optional[int]
    tong_thue: Optional[int]
    tong_tien: Optional[int]
    mccqt: Optional[str]
    co_chu_ky_nguoi_ban: bool
    co_chu_ky_cqt: bool
    items: list[XmlItem] = field(default_factory=list)

    def ref(self) -> Optional[InvoiceRef]:
        if self.seller_mst and self.khhdon and self.shdon is not None:
            return InvoiceRef(self.seller_mst, self.khmshdon or 1, self.khhdon, self.shdon)
        return None
