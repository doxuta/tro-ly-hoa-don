from datetime import date
from pathlib import Path

import pytest

from trolyhoadon.extract_text import extract_from_text, pdf_text
from trolyhoadon.gdt import GdtClient
from trolyhoadon.models import ExtractedInvoice
from trolyhoadon.pipeline import Pipeline, detect_kind
from trolyhoadon.store import Store
from trolyhoadon.vision import VisionExtractor

from .fake_portal import FakePortal
from .helpers import make_invoice_xml


class ScriptedAsker:
    """Người gõ captcha giả: lần lượt trả các câu trả lời đã định."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = 0

    async def ask(self, png, svg, attempt):
        self.asked += 1
        assert png is None or png[:4] == b"\x89PNG"
        return self.answers.pop(0) if self.answers else None


class FakeBeec:
    def __init__(self, ok=True):
        self.ok = ok
        self.imported = []

    async def import_xml(self, path: Path):
        self.imported.append(path)
        return self.ok, "ok" if self.ok else "không thấy nút Lưu"


def make_pipeline(cfg, portal, beec=None, tax_code=None):
    if tax_code:
        cfg.tax_code = tax_code
    store = Store(cfg.db_path)
    gdt = GdtClient(cfg.tax_code, lambda: "dung-mat-khau", store, transport=portal.transport, min_delay=0)
    return Pipeline(cfg, store, gdt, VisionExtractor(None, "x"), beec), store


@pytest.mark.asyncio
async def test_real_pdf_end_to_end(cfg, sample_pdf):
    """PDF hóa đơn thật -> cổng thuế giả trả XML có cùng định danh -> lưu + nhập BEEC."""
    ex = extract_from_text(pdf_text(sample_pdf))
    portal = FakePortal()
    xml = make_invoice_xml(
        seller_mst=ex.seller_mst, seller_name=ex.seller_name, buyer_mst=ex.buyer_mst,
        khhdon=ex.khhdon, shdon=ex.shdon, total=ex.tong_tien,
    )
    portal.add_invoice(xml, {"nbmst": ex.seller_mst, "khmshdon": 1, "khhdon": ex.khhdon, "shdon": ex.shdon, "tthai": 1})
    beec = FakeBeec()
    pipeline, store = make_pipeline(cfg, portal, beec, tax_code=ex.buyer_mst)
    asker = ScriptedAsker("SAI", "AB12CD")

    res = await pipeline.process(sample_pdf, "hoa-don.pdf", "telegram", asker)
    assert res.ok, res.text()
    assert asker.asked == 2  # lần 1 gõ sai captcha, lần 2 đúng
    assert res.xml_path.read_bytes() == xml  # lưu NGUYÊN VĂN XML từ cổng thuế
    assert res.xml_path.parent.name == f"{ex.ngay_lap:%Y-%m}"
    assert f"{ex.khmshdon}{ex.khhdon}" in res.xml_path.name and f"{ex.shdon:08d}" in res.xml_path.name
    assert (res.xml_path.parent / "Bản PDF - ảnh" / (res.xml_path.stem + ".pdf")).exists()
    assert beec.imported == [res.xml_path] and "Đã nhập vào BEEC" in res.text()

    # Gửi lại cùng hóa đơn: không gọi cổng thuế nữa
    n_requests = len(portal.requests)
    again = await pipeline.process(sample_pdf, "hoa-don.pdf", "telegram", asker)
    assert again.duplicate and len(portal.requests) == n_requests
    store.close()


@pytest.mark.asyncio
async def test_pdf_for_another_buyer_is_refused_without_login(cfg, sample_pdf):
    portal = FakePortal()
    pipeline, store = make_pipeline(cfg, portal, tax_code="8999999999")
    res = await pipeline.process(sample_pdf, "a.pdf", "telegram", ScriptedAsker("AB12CD"))
    assert not res.ok and "không xuất cho nhà thuốc" in res.title
    assert portal.requests == []
    store.close()


@pytest.mark.asyncio
async def test_misread_serial_is_recovered_by_list_search(cfg, monkeypatch):
    """Ảnh mờ đọc sai ký hiệu -> tìm theo MST bán + số + ngày trong danh sách mua vào."""
    portal = FakePortal()
    xml = make_invoice_xml(khhdon="C26TAA", shdon=77, ngay="2026-11-20")
    portal.add_invoice(xml, {"nbmst": "0300000001", "khmshdon": 1, "khhdon": "C26TAA", "shdon": 77, "tthai": 1, "tgtttbso": 1234567})
    pipeline, store = make_pipeline(cfg, portal)

    async def fake_read(data, kind):
        return ExtractedInvoice(seller_mst="0300000001", khmshdon=1, khhdon="C26TAB", shdon=77,
                                ngay_lap=date(2026, 11, 20), tong_tien=1234567, nguon="anh")

    monkeypatch.setattr(pipeline, "read_invoice_file", fake_read)
    res = await pipeline.process(b"\xff\xd8\xff\xe0fakejpeg", "anh.jpg", "telegram", ScriptedAsker("AB12CD"))
    # Ký hiệu đọc từ ảnh khác XML -> vẫn lấy đúng XML, nhưng báo điểm không khớp để người xem lại
    assert res.xml_path is not None and res.xml_path.read_bytes() == xml
    assert any("Ký hiệu khác nhau" in e for e in res.errors)
    store.close()


@pytest.mark.asyncio
async def test_cancelled_invoice_not_imported(cfg, monkeypatch):
    portal = FakePortal()
    xml = make_invoice_xml(shdon=5)
    portal.add_invoice(xml, {"nbmst": "0300000001", "khmshdon": 1, "khhdon": "C26TAA", "shdon": 5, "tthai": 6})
    beec = FakeBeec()
    pipeline, store = make_pipeline(cfg, portal, beec)

    async def fake_read(data, kind):
        return ExtractedInvoice(seller_mst="0300000001", khmshdon=1, khhdon="C26TAA", shdon=5, ngay_lap=date(2026, 11, 30))

    monkeypatch.setattr(pipeline, "read_invoice_file", fake_read)
    res = await pipeline.process(b"%PDF-1.4 fake", "x.pdf", "telegram", ScriptedAsker("AB12CD"))
    assert not res.ok and any("bị hủy" in e for e in res.errors)
    assert beec.imported == [] and res.xml_path.parent.name == "Cần xem lại"
    store.close()


@pytest.mark.asyncio
async def test_xml_upload_needs_no_portal(cfg):
    portal = FakePortal()
    beec = FakeBeec()
    pipeline, store = make_pipeline(cfg, portal, beec)
    xml = make_invoice_xml(shdon=999)
    res = await pipeline.process(xml, "hd.xml", "thu-muc", None)
    assert res.ok and portal.requests == [] and beec.imported == [res.xml_path]
    store.close()


@pytest.mark.asyncio
async def test_no_original_gives_manual_hint(cfg, monkeypatch):
    portal = FakePortal()
    portal.add_invoice(make_invoice_xml(shdon=8), {"nbmst": "0300000001", "khmshdon": 1, "khhdon": "C26TAA", "shdon": 8})
    portal.no_original.add(("0300000001", 1, "C26TAA", 8))
    pipeline, store = make_pipeline(cfg, portal)

    async def fake_read(data, kind):
        return ExtractedInvoice(seller_mst="0300000001", khmshdon=1, khhdon="C26TAA", shdon=8,
                                ma_tra_cuu="ABC123", link_tra_cuu="https://www.meinvoice.vn/tra-cuu")

    monkeypatch.setattr(pipeline, "read_invoice_file", fake_read)
    res = await pipeline.process(b"%PDF-1.4 fake", "x.pdf", "telegram", ScriptedAsker("AB12CD"))
    assert not res.ok and "không có XML gốc" in res.title and "ABC123" in res.text()
    store.close()


@pytest.mark.asyncio
async def test_session_expiry_relogins_once(cfg, monkeypatch):
    portal = FakePortal()
    portal.add_invoice(make_invoice_xml(shdon=3), {"nbmst": "0300000001", "khmshdon": 1, "khhdon": "C26TAA", "shdon": 3})
    pipeline, store = make_pipeline(cfg, portal)

    async def fake_read(data, kind):
        return ExtractedInvoice(seller_mst="0300000001", khmshdon=1, khhdon="C26TAA", shdon=3)

    monkeypatch.setattr(pipeline, "read_invoice_file", fake_read)
    asker = ScriptedAsker("AB12CD", "AB12CD")
    await pipeline.ensure_login(asker)
    portal.expire_next_export = True
    res = await pipeline.process(b"%PDF-1.4 fake", "x.pdf", "telegram", asker)
    assert res.ok and asker.asked == 2
    store.close()


@pytest.mark.asyncio
async def test_sync_month(cfg):
    portal = FakePortal()
    for n in (1, 2, 3):
        portal.add_invoice(make_invoice_xml(shdon=n), {"nbmst": "0300000001", "khmshdon": 1, "khhdon": "C26TAA", "shdon": n, "ttxly": 5, "tthai": 1, "nbten": "CTY MAU"})
    portal.rows.append({"nbmst": "0500000005", "khmshdon": 1, "khhdon": "K26TAA", "shdon": 4, "ttxly": 6, "tthai": 1, "nbten": "CTY KHONG MA"})
    portal.rows.append({"nbmst": "0300000001", "khmshdon": 1, "khhdon": "C26TAA", "shdon": 9, "ttxly": 5, "tthai": 6, "nbten": "CTY MAU"})
    pipeline, store = make_pipeline(cfg, portal)
    report = await pipeline.sync_month(2026, 11, ScriptedAsker("AB12CD"))
    assert report.total == 5 and len(report.new) == 3 and len(report.no_xml) == 1 and len(report.cancelled) == 1
    again = await pipeline.sync_month(2026, 11, ScriptedAsker())
    assert again.existing == 3 and not again.new
    assert "Mới tải về: 3" in report.text()
    store.close()


def test_detect_kind():
    assert detect_kind(b"%PDF-1.7") == "pdf"
    assert detect_kind(b"\xff\xd8\xff\xe0") == "image"
    assert detect_kind(b"\x00\x00\x00\x18ftypheic....") == "image"
    assert detect_kind(b'<?xml version="1.0"?><HDon/>') == "xml"
    assert detect_kind(b"PK\x03\x04") == "zip"
    assert detect_kind(b"hello", "a.txt") is None


def pdf_with_attachment(xml: bytes) -> bytes:
    import io

    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument.new()
    pdf.new_page(595, 842)
    att = pdf.new_attachment("hoadon.xml")
    att.set_data(xml)
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_unsigned_code_invoice_uses_xml_attached_in_pdf(cfg, monkeypatch):
    """Hóa đơn KHÔNG mã (K...) có XML đính kèm trong PDF -> dùng luôn, không cần cổng thuế."""
    portal = FakePortal()
    xml = make_invoice_xml(khhdon="K26TAA", shdon=31, with_mccqt=False)
    pdf = pdf_with_attachment(xml)
    pipeline, store = make_pipeline(cfg, portal)

    async def fake_read(data, kind):
        return ExtractedInvoice(seller_mst="0300000001", khmshdon=1, khhdon="K26TAA", shdon=31)

    monkeypatch.setattr(pipeline, "read_invoice_file", fake_read)
    res = await pipeline.process(pdf, "k.pdf", "telegram", ScriptedAsker())
    assert res.ok and res.xml_path.read_bytes() == xml and portal.requests == []
    assert any("đính kèm trong PDF" in w for w in res.warnings)
    store.close()


@pytest.mark.asyncio
async def test_scanned_pdf_with_attachment_works_without_ai(cfg):
    portal = FakePortal()
    xml = make_invoice_xml(shdon=32)
    pipeline, store = make_pipeline(cfg, portal)
    res = await pipeline.process(pdf_with_attachment(xml), "scan.pdf", "thu-muc", None)
    assert res.ok and res.xml_path.read_bytes() == xml
    store.close()


@pytest.mark.asyncio
async def test_skipping_captcha_does_not_ask_twice(cfg, monkeypatch):
    portal = FakePortal()
    pipeline, store = make_pipeline(cfg, portal)

    async def fake_read(data, kind):
        return ExtractedInvoice(seller_mst="0300000001", khmshdon=1, khhdon="C26TAA", shdon=3, ngay_lap=date(2026, 11, 1))

    monkeypatch.setattr(pipeline, "read_invoice_file", fake_read)
    asker = ScriptedAsker(None)
    res = await pipeline.process(b"%PDF-1.4 fake", "x.pdf", "telegram", asker)
    assert not res.ok and asker.asked == 1 and "captcha" in res.text()
    store.close()
