from datetime import date

import pytest

from trolyhoadon.models import ExtractedInvoice
from trolyhoadon.xml_invoice import NotInvoiceXml, compare, parse_invoice_xml, summary_line, xml_from_zip

from .helpers import make_invoice_xml, make_portal_zip


def test_parse_basic_fields():
    x = parse_invoice_xml(make_invoice_xml())
    assert (x.khmshdon, x.khhdon, x.shdon) == (1, "C26TAA", 123)
    assert x.ngay_lap == date(2026, 11, 30)
    assert x.seller_mst == "0300000001" and x.buyer_mst == "8000000001"
    assert x.tong_tien == 1234567
    assert x.mccqt and x.co_chu_ky_nguoi_ban and x.co_chu_ky_cqt
    assert len(x.items) == 2
    assert x.items[0].so_lo == "LO001" and x.items[0].han_dung == "27/06/2029"
    assert "1.234.567đ" in summary_line(x)


def test_zip_from_portal_prefers_invoice_xml():
    xml = make_invoice_xml(shdon=55)
    assert parse_invoice_xml(xml_from_zip(make_portal_zip(xml))).shdon == 55


def test_wrapped_and_namespaced():
    inner = make_invoice_xml(namespace=True).decode().split("?>", 1)[1]
    wrapped = f'<TDiep><TTChung/><DLieu>{inner}</DLieu></TDiep>'.encode()
    assert parse_invoice_xml(wrapped).shdon == 123


def test_rejects_non_invoice_and_dangerous_xml():
    with pytest.raises(NotInvoiceXml):
        parse_invoice_xml(b"<root><a/></root>")
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]><HDon>&b;</HDon>'
    with pytest.raises(NotInvoiceXml):
        parse_invoice_xml(bomb)


def test_compare_ok_and_mismatches():
    x = parse_invoice_xml(make_invoice_xml())
    ex = ExtractedInvoice(seller_mst="0300000001", khmshdon=1, khhdon="C26TAA", shdon=123, tong_tien=1234567)
    assert compare(ex, x, "8000000001") == ([], [])

    errors, _ = compare(ex, x, "8999999999")
    assert any("KHÔNG phải MST của nhà thuốc" in e for e in errors)

    ex2 = ExtractedInvoice(seller_mst="0300000001", khhdon="C26TAA", shdon=124, tong_tien=99)
    errors, warnings = compare(ex2, x, "8000000001")
    assert any("Số hóa đơn khác nhau" in e for e in errors)
    assert any("Tổng tiền khác nhau" in w for w in warnings)


def test_compare_warns_missing_signature_and_code():
    x = parse_invoice_xml(make_invoice_xml(with_signature=False, with_mccqt=False))
    _, warnings = compare(None, x, None)
    assert any("chữ ký số" in w for w in warnings)
    assert any("MCCQT" in w for w in warnings)
