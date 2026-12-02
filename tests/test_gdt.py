from datetime import date

import pytest

from trolyhoadon import gdt as g
from trolyhoadon.models import InvoiceRef
from trolyhoadon.store import Store

from .fake_portal import FakePortal
from .helpers import make_invoice_xml


def client(portal: FakePortal, store=None, password="dung-mat-khau") -> g.GdtClient:
    return g.GdtClient("8000000001", lambda: password, store, transport=portal.transport, min_delay=0)


@pytest.mark.asyncio
async def test_login_export_and_headers(tmp_path):
    portal = FakePortal()
    ref = InvoiceRef("0300000001", 1, "C26TAA", 123)
    portal.add_invoice(make_invoice_xml(), {"nbmst": ref.nbmst, "khmshdon": 1, "khhdon": "C26TAA", "shdon": 123})
    store = Store(tmp_path / "db.sqlite")
    c = client(portal, store)

    cap = await c.get_captcha()
    assert cap.png()[:8] == b"\x89PNG\r\n\x1a\n"
    with pytest.raises(g.CaptchaWrong):
        await c.login(cap, "sai")
    await c.login(await c.get_captcha(), "AB12CD")
    assert c.has_valid_token()
    assert store.get_meta("gdt_token")  # nhớ phiên qua lần khởi động sau

    xml = await c.export_xml(ref)
    assert b"<SHDon>123</SHDon>" in xml
    export_req = portal.requests[-1]
    assert export_req.url.path == "/api/query/invoices/export-xml"
    assert dict(export_req.url.params) == {"nbmst": "0300000001", "khhdon": "C26TAA", "shdon": "123", "khmshdon": "1"}
    assert export_req.headers["authorization"].startswith("Bearer ")
    assert all(r.headers.get("request-id") for r in portal.requests)
    login_req = [r for r in portal.requests if r.url.path.endswith("authenticate")][-1]
    assert login_req.headers["origin"] == "https://hoadondientu.gdt.gov.vn"
    await c.aclose()


@pytest.mark.asyncio
async def test_wrong_password_blocks_further_logins(tmp_path):
    portal = FakePortal()
    store = Store(tmp_path / "db.sqlite")
    c = client(portal, store, password="sai-mat-khau")
    with pytest.raises(g.LoginRejected):
        await c.login(await c.get_captcha(), "AB12CD")
    with pytest.raises(g.LoginBlocked):
        await c.login(await c.get_captcha(), "AB12CD")
    logins = [r for r in portal.requests if r.url.path.endswith("authenticate")]
    assert len(logins) == 1  # không gửi lần 2 -> tránh khóa tài khoản
    c.clear_login_block()
    await c.aclose()


@pytest.mark.asyncio
async def test_no_original_and_session_expired():
    portal = FakePortal()
    ref = InvoiceRef("0300000001", 1, "C26TAA", 9)
    portal.add_invoice(make_invoice_xml(shdon=9), {"nbmst": ref.nbmst, "khmshdon": 1, "khhdon": "C26TAA", "shdon": 9})
    portal.no_original.add((ref.nbmst, 1, "C26TAA", 9))
    c = client(portal)
    await c.login(await c.get_captcha(), "AB12CD")
    with pytest.raises(g.NoOriginalXml):
        await c.export_xml(ref)
    portal.no_original.clear()
    portal.expire_next_export = True
    with pytest.raises(g.SessionExpired):
        await c.export_xml(ref)
    assert not c.has_valid_token()
    await c.aclose()


@pytest.mark.asyncio
async def test_waf_block_detected():
    portal = FakePortal()
    c = client(portal)
    c._headers_orig = c._headers
    c._headers = lambda kind: {k: v for k, v in c._headers_orig(kind).items() if k != "request-id"}
    with pytest.raises(g.PortalBlocked):
        await c.get_captcha()
    await c.aclose()


@pytest.mark.asyncio
async def test_list_and_find_with_pagination():
    portal = FakePortal()
    for n in range(1, 6):
        portal.rows.append({"nbmst": "0300000001", "khmshdon": 1, "khhdon": "C26TAA", "shdon": n, "tgtttbso": n * 1000})
    portal.rows.append({"nbmst": "0400000002", "khmshdon": 1, "khhdon": "C26TBB", "shdon": 3, "tgtttbso": 5})
    c = client(portal)
    await c.login(await c.get_captcha(), "AB12CD")
    rows = await c.list_purchases(date(2026, 11, 1), date(2026, 11, 30))
    assert len(rows) == 6
    q = [r for r in portal.requests if r.url.path.endswith("/purchase")][0]
    assert q.url.params["search"] == "tdlap=ge=01/11/2026T00:00:00;tdlap=le=30/11/2026T23:59:59"
    row = await c.find_purchase("0400000002", 3, date(2026, 11, 15))
    assert g.row_to_ref(row) == InvoiceRef("0400000002", 1, "C26TBB", 3)
    await c.aclose()


def test_month_chunks_and_jwt():
    assert g.month_chunks(date(2026, 10, 30), date(2026, 12, 2)) == [
        (date(2026, 10, 30), date(2026, 10, 31)),
        (date(2026, 11, 1), date(2026, 11, 30)),
        (date(2026, 12, 1), date(2026, 12, 2)),
    ]
    from .helpers import make_jwt

    assert g.jwt_exp(make_jwt(100)) is not None
    assert g.jwt_exp("khong-phai-jwt") is None
