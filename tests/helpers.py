"""Dữ liệu GIẢ cho kiểm thử: dựng XML có cấu trúc giống hóa đơn TT78.

Chỉ dùng trong test, không phải hóa đơn thật.
"""

from __future__ import annotations

import base64
import io
import json
import time
import zipfile
from typing import Optional


def make_jwt(exp_in: int = 1200) -> str:
    def b64(d: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")

    return f"{b64({'alg': 'HS256'})}.{b64({'sub': 'test', 'exp': int(time.time()) + exp_in})}.chukygia"


def make_invoice_xml(
    seller_mst: str = "0300000001",
    seller_name: str = "CÔNG TY TNHH DƯỢC PHẨM MẪU",
    buyer_mst: Optional[str] = "8000000001",
    khmshdon: int = 1,
    khhdon: str = "C26TAA",
    shdon: int = 123,
    ngay: str = "2026-11-30",
    total: int = 1234567,
    with_signature: bool = True,
    with_mccqt: bool = True,
    namespace: bool = False,
) -> bytes:
    buyer = f"<MST>{buyer_mst}</MST>" if buyer_mst else ""
    sig_ns = ' xmlns="http://www.w3.org/2000/09/xmldsig#"'
    sig = f"<Signature{sig_ns}><SignedInfo/><SignatureValue>abc</SignatureValue></Signature>"
    root_attr = ' xmlns:inv="http://example.invalid/inv"' if namespace else ""
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<HDon{root_attr}>
  <DLHDon Id="data">
    <TTChung>
      <PBan>2.1.0</PBan>
      <THDon>HÓA ĐƠN GIÁ TRỊ GIA TĂNG</THDon>
      <KHMSHDon>{khmshdon}</KHMSHDon>
      <KHHDon>{khhdon}</KHHDon>
      <SHDon>{shdon}</SHDon>
      <NLap>{ngay}</NLap>
      <DVTTe>VND</DVTTe>
    </TTChung>
    <NDHDon>
      <NBan><Ten>{seller_name}</Ten><MST>{seller_mst}</MST></NBan>
      <NMua><Ten>HỘ KINH DOANH MẪU</Ten>{buyer}</NMua>
      <DSHHDVu>
        <HHDVu>
          <TChat>1</TChat><STT>1</STT><THHDVu>THUỐC MẪU 500MG</THHDVu><DVTinh>Hộp</DVTinh>
          <SLuong>2</SLuong><DGia>27619</DGia><ThTien>55238</ThTien><TSuat>5%</TSuat>
          <TTKhac>
            <TTin><TTruong>SoLo</TTruong><KDLieu>string</KDLieu><DLieu>LO001</DLieu></TTin>
            <TTin><TTruong>HanSuDung</TTruong><KDLieu>string</KDLieu><DLieu>27/06/2029</DLieu></TTin>
          </TTKhac>
        </HHDVu>
        <HHDVu>
          <TChat>1</TChat><STT>2</STT><THHDVu>SIRO MẪU</THHDVu><DVTinh>Chai</DVTinh>
          <SLuong>1</SLuong><DGia>100000</DGia><ThTien>100000</ThTien><TSuat>8%</TSuat>
        </HHDVu>
      </DSHHDVu>
      <TToan>
        <TgTCThue>{total - 100000}</TgTCThue>
        <TgTThue>100000</TgTThue>
        <TgTTTBSo>{total}</TgTTTBSo>
      </TToan>
    </NDHDon>
  </DLHDon>
  {"<MCCQT Id='cqt'>00260000000000000000000000000000AB</MCCQT>" if with_mccqt else ""}
  <DSCKS>
    <NBan>{sig if with_signature else ""}</NBan>
    <NMua/>
    <CQT>{sig if with_mccqt else ""}</CQT>
  </DSCKS>
</HDon>"""
    return xml.encode("utf-8")


def make_portal_zip(xml: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("invoice.html", "<html>ban the hien</html>")
        zf.writestr("details.js", "var x = 1;")
        zf.writestr("invoice.xml", xml)
    return buf.getvalue()


CAPTCHA_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="50" viewBox="0,0,200,50">'
    '<path d="M10 40 C 50 10, 100 60, 190 15" stroke="#555" fill="none"/>'
    '<path fill="#333" d="M20 10L40 10L40 40L20 40Z"/></svg>'
)
