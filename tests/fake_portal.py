"""Cổng thuế GIẢ (httpx.MockTransport) để kiểm thử, theo đúng hình dạng API đã ghi nhận."""

from __future__ import annotations

import json
from typing import Optional

import httpx

from .helpers import CAPTCHA_SVG, make_jwt, make_portal_zip


class FakePortal:
    def __init__(self, password: str = "dung-mat-khau", captcha_answer: str = "AB12CD"):
        self.password = password
        self.captcha_answer = captcha_answer
        self.invoices: dict[tuple, bytes] = {}  # (nbmst, khmshdon, khhdon, shdon) -> xml
        self.rows: list[dict] = []
        self.no_original: set[tuple] = set()
        self.requests: list[httpx.Request] = []
        self.token: Optional[str] = None
        self.expire_next_export = False
        self.page_size = 2
        self.captcha_count = 0

    def add_invoice(self, xml: bytes, row: dict) -> None:
        key = (row["nbmst"], int(row["khmshdon"]), row["khhdon"], int(row["shdon"]))
        self.invoices[key] = xml
        self.rows.append(row)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _auth_ok(self, request: httpx.Request) -> bool:
        return self.token is not None and request.headers.get("authorization") == f"Bearer {self.token}"

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not request.headers.get("request-id"):
            return httpx.Response(403, json={"status": 403, "message": "Hệ thống phát hiện hành vi không hợp lệ. Yêu cầu đã bị chặn."})
        path = request.url.path
        if path == "/api/captcha":
            self.captcha_count += 1
            return httpx.Response(200, json={"key": f"k{self.captcha_count}", "content": CAPTCHA_SVG})
        if path == "/api/security-taxpayer/authenticate":
            body = json.loads(request.content)
            if body.get("cvalue") != self.captcha_answer:
                return httpx.Response(400, json={"message": "Mã captcha không đúng"})
            if body.get("password") != self.password:
                return httpx.Response(401, json={"message": "Tên đăng nhập hoặc mật khẩu không đúng"})
            self.token = make_jwt()
            return httpx.Response(200, json={"token": self.token})
        if not self._auth_ok(request):
            return httpx.Response(401, json={"message": "Unauthorized"})
        if path.endswith("/invoices/export-xml"):
            if self.expire_next_export:
                self.expire_next_export = False
                self.token = None
                return httpx.Response(401, json={"message": "Token hết hạn"})
            q = request.url.params
            key = (q["nbmst"], int(q["khmshdon"]), q["khhdon"], int(q["shdon"]))
            if key in self.no_original:
                return httpx.Response(500, json={"message": "Không tồn tại hồ sơ gốc của hóa đơn."})
            if key not in self.invoices:
                return httpx.Response(500, json={"message": "Không tìm thấy hóa đơn"})
            return httpx.Response(200, content=make_portal_zip(self.invoices[key]), headers={"content-type": "application/zip"})
        if path == "/api/query/invoices/purchase":
            start = int(request.url.params.get("state") or 0)
            page = self.rows[start: start + self.page_size]
            nxt = start + self.page_size
            return httpx.Response(
                200,
                json={"datas": page, "total": len(self.rows), "state": str(nxt) if nxt < len(self.rows) else None},
            )
        return httpx.Response(404, json={"message": "not found"})
