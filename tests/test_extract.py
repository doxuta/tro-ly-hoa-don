import json
import os
from datetime import date
from pathlib import Path

from trolyhoadon.extract_text import extract_from_text, has_text_layer, parse_vn_amount, pdf_first_page_png, pdf_text
from trolyhoadon.models import normalize_mst, split_ky_hieu


def test_real_pdf_reads_all_fields(sample_pdf):
    """PDF hóa đơn thật (không đưa lên git): đọc đủ các trường, đúng định dạng.

    Muốn so từng giá trị: đặt TLHD_SAMPLE_EXPECT = file JSON {"seller_mst": ..., "shdon": ...}.
    """
    text = pdf_text(sample_pdf)
    assert has_text_layer(text)
    inv = extract_from_text(text)
    assert inv.ref() is not None, inv.missing()
    assert normalize_mst(inv.seller_mst) == inv.seller_mst
    assert inv.seller_name
    assert inv.shdon and inv.shdon > 0 and inv.ngay_lap
    if inv.khhdon.startswith("C"):
        assert inv.ma_cqt and len(inv.ma_cqt) >= 30
    assert inv.tong_tien and inv.tong_tien > 0
    # MST người mua là của nhà thuốc, không phải MST của nhà cung cấp phần mềm in ở chân trang
    assert inv.buyer_mst and inv.buyer_mst != inv.seller_mst and inv.buyer_mst != "0101243150"
    expect_file = os.environ.get("TLHD_SAMPLE_EXPECT")
    if expect_file and Path(expect_file).exists():
        for key, value in json.loads(Path(expect_file).read_text(encoding="utf-8")).items():
            got = getattr(inv, key)
            got = got.isoformat() if isinstance(got, date) else got
            assert got == value, f"{key}: đọc được {got!r}, mong đợi {value!r}"


def test_real_pdf_renders_png(sample_pdf):
    png = pdf_first_page_png(sample_pdf, scale=1.0)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


VIETTEL_STYLE = """CÔNG TY CỔ PHẦN DƯỢC PHẨM MẪU
Mã số thuế (Tax code): 0 3 0 0 1 2 3 4 5 6
Địa chỉ: 1 Đường Mẫu, TP Đà Nẵng
HÓA ĐƠN GIÁ TRỊ GIA TĂNG
Mẫu số (Form): 1
Ký hiệu (Serial): C26TAB
Số (No.): 0000789
Ngày (Date) 05 tháng (month) 12 năm (year) 2026
Mã của cơ quan thuế: 0026ABCDEF0123456789ABCDEF01234567
Họ tên người mua hàng (Buyer):
Tên đơn vị: NHÀ THUỐC MẪU
Mã số thuế (Tax code): 8000000001
Số tài khoản: 123456
Tổng tiền thanh toán (Total payment): 1,250,000
Số tiền viết bằng chữ: Một triệu hai trăm năm mươi nghìn đồng
Mã tra cứu hóa đơn: AB-12_XYZ
Tra cứu tại: https://vinvoice.viettel.vn/utilities/invoice-search
"""


def test_other_template_layout():
    inv = extract_from_text(VIETTEL_STYLE)
    assert inv.seller_mst == "0300123456"
    assert inv.buyer_mst == "8000000001"
    assert (inv.khmshdon, inv.khhdon, inv.shdon) == (1, "C26TAB", 789)
    assert inv.ngay_lap == date(2026, 12, 5)
    assert inv.ma_cqt == "0026ABCDEF0123456789ABCDEF01234567"
    assert inv.ma_tra_cuu == "AB-12_XYZ"
    assert inv.tong_tien == 1250000
    assert inv.link_tra_cuu.startswith("https://vinvoice.viettel.vn")
    assert inv.seller_name == "CÔNG TY CỔ PHẦN DƯỢC PHẨM MẪU"


def test_mau_so_is_not_invoice_number():
    text = "Mẫu số: 2\nKý hiệu: C26TBB\nSố hóa đơn: 45\nMST: 0300000001\nNgười mua: A\nMST: 8000000001\n"
    inv = extract_from_text(text)
    assert inv.shdon == 45
    assert (inv.khmshdon, inv.khhdon) == (2, "C26TBB")


def test_branch_mst_and_ascii_labels():
    text = "Don vi ban hang: CHI NHANH CONG TY MAU\nMa so thue: 0100100417-007\nKy hieu: 1K26TCC So: 12\nNguoi mua hang\nMa so thue: 8000000001\n"
    inv = extract_from_text(text)
    assert inv.seller_mst == "0100100417-007"
    assert inv.seller_name == "CHI NHANH CONG TY MAU"
    assert (inv.khmshdon, inv.khhdon, inv.shdon) == (1, "K26TCC", 12)


def test_mst_not_glued_to_phone_number():
    text = "Mã số thuế: 0300123456 0905123456\nNgười mua\nMã số thuế: 8000000001"
    assert extract_from_text(text).seller_mst == "0300123456"


def test_helpers():
    assert parse_vn_amount("1.234.567") == 1234567
    assert parse_vn_amount("27.619,00") == 27619
    assert parse_vn_amount("1,234,567.00") == 1234567
    assert normalize_mst("0 3 0 0 1 2 3 4 5 6") == "0300123456"
    assert normalize_mst("123") is None
    assert split_ky_hieu("1c26tyy") == (1, "C26TYY")
    assert split_ky_hieu("C26TYY") == (None, "C26TYY")
    assert split_ky_hieu("xyz") == (None, None)
