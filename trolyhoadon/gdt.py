"""Client cổng hóa đơn điện tử của Tổng cục Thuế: https://hoadondientu.gdt.gov.vn

Cổng thuế không có API công khai. Các đường dẫn dưới đây là đúng những gì trang web
của cổng thuế gọi, đã được nhiều công cụ mã nguồn mở kiểm chứng (7–10/2026):
  GET  /api/captcha                              -> {key, content: <svg>}
  POST /api/security-taxpayer/authenticate       -> {token} (JWT có hạn 'exp')
  GET  /api/query/invoices/purchase?...          -> {datas, total, state}
  GET  /api/{query|sco-query}/invoices/export-xml?nbmst&khhdon&shdon&khmshdon -> ZIP (invoice.xml)
Mọi request phải có header 'request-id' (từ 09/2026, thiếu là bị tường lửa chặn 403).
Nếu cổng thuế đổi cách hoạt động, chỉ cần sửa file này.

Captcha luôn do NGƯỜI gõ (mẹ hoặc Matthew) — chương trình không tự giải captcha.
"""

from __future__ import annotations

import asyncio
import base64
import calendar
import json
import logging
import ssl
import time
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable, Optional, Protocol

import httpx

from .extract_text import fold
from .models import InvoiceRef
from .xml_invoice import NotInvoiceXml, xml_from_zip

log = logging.getLogger(__name__)

BASE = "https://hoadondientu.gdt.gov.vn"
API = BASE + "/api"
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/158.0.0.0 Safari/537.36"
)
WAF_SIGNATURE = "hanh vi khong hop le"  # "Hệ thống phát hiện hành vi không hợp lệ"


# ------------------------------------------------------------------ lỗi


class GdtError(Exception):
    """Lỗi khi làm việc với cổng thuế; .args[0] là câu báo cho người dùng."""


class CaptchaWrong(GdtError):
    pass


class LoginRejected(GdtError):
    """Sai tài khoản/mật khẩu — KHÔNG tự thử lại (tránh bị khóa tài khoản)."""


class AccountLocked(GdtError):
    pass


class LoginBlocked(GdtError):
    """Chương trình tạm dừng đăng nhập sau lần sai mật khẩu gần đây."""


class SessionExpired(GdtError):
    pass


class NoOriginalXml(GdtError):
    """Cổng thuế không có hồ sơ XML gốc của hóa đơn này."""


class PortalBlocked(GdtError):
    pass


class PortalUnavailable(GdtError):
    pass


# ------------------------------------------------------------------ tiện ích


@dataclass
class Captcha:
    key: str
    svg: str

    def png(self) -> Optional[bytes]:
        return svg_to_png(self.svg)


def svg_to_png(svg: str) -> Optional[bytes]:
    """Vẽ captcha SVG thành PNG (nền trắng) để gửi qua Telegram / hiện trên máy."""
    try:
        import resvg_py
    except ImportError:
        log.warning("Thiếu thư viện resvg-py, không vẽ được captcha.")
        return None
    try:
        # Nền trắng, phóng to gấp 3 cho dễ đọc trên điện thoại.
        return bytes(resvg_py.svg_to_bytes(svg_string=svg, background="#ffffff", zoom=3))
    except TypeError:
        try:
            return bytes(resvg_py.svg_to_bytes(svg_string=svg))
        except Exception:  # pragma: no cover
            log.exception("Không vẽ được captcha")
            return None
    except Exception:  # pragma: no cover
        log.exception("Không vẽ được captcha")
        return None


def jwt_exp(token: str) -> Optional[float]:
    """Đọc thời điểm hết hạn (epoch giây) trong JWT; None nếu không đọc được."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
        exp = data.get("exp")
        return float(exp) if exp is not None else None
    except Exception:
        return None


def month_chunks(start: date, end: date) -> list[tuple[date, date]]:
    """Chia khoảng ngày theo từng tháng (cổng thuế giới hạn khoảng tìm kiếm)."""
    chunks = []
    cur = start
    while cur <= end:
        last = date(cur.year, cur.month, calendar.monthrange(cur.year, cur.month)[1])
        chunk_end = min(last, end)
        chunks.append((cur, chunk_end))
        cur = chunk_end + timedelta(days=1)
    return chunks


def row_to_ref(row: dict) -> Optional[InvoiceRef]:
    try:
        return InvoiceRef(
            nbmst=str(row["nbmst"]).strip(),
            khmshdon=int(row.get("khmshdon") or 1),
            khhdon=str(row["khhdon"]).strip().upper(),
            shdon=int(row["shdon"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


TTHAI_TEXT = {
    1: "Hóa đơn mới",
    2: "Hóa đơn thay thế",
    3: "Hóa đơn điều chỉnh",
    4: "Hóa đơn đã bị thay thế",
    5: "Hóa đơn đã bị điều chỉnh",
    6: "Hóa đơn đã bị hủy",
}


class TokenStore(Protocol):
    def get_meta(self, key: str) -> Optional[str]: ...

    def set_meta(self, key: str, value: Optional[str]) -> None: ...


def _ssl_context(verify: bool):
    if not verify:
        return False
    try:
        import truststore  # dùng kho chứng chỉ của Windows: xử lý tốt chuỗi chứng chỉ thiếu

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:  # pragma: no cover
        return True


# ------------------------------------------------------------------ client


class GdtClient:
    def __init__(
        self,
        username: str,
        password: Callable[[], Optional[str]],
        store: Optional[TokenStore] = None,
        *,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        min_delay: float = 1.0,
        timeout: float = 45.0,
        user_agent: str = DEFAULT_UA,
        verify_tls: bool = True,
    ):
        self.username = username
        self._password = password
        self._store = store
        self._min_delay = min_delay
        self._last_request = 0.0
        self._token: Optional[str] = store.get_meta("gdt_token") if store else None
        self._login_lock = asyncio.Lock()
        self._ua = user_agent
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=timeout,
            verify=_ssl_context(verify_tls) if transport is None else True,
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    # ---------------- trạng thái đăng nhập

    @property
    def login_lock(self) -> asyncio.Lock:
        return self._login_lock

    def has_valid_token(self, margin: float = 60.0) -> bool:
        if not self._token:
            return False
        exp = jwt_exp(self._token)
        if exp is None:
            return True  # không đọc được hạn: cứ dùng, hết hạn sẽ nhận 401
        return exp - margin > time.time()

    def forget_token(self) -> None:
        self._token = None
        if self._store:
            self._store.set_meta("gdt_token", None)

    def login_blocked_until(self) -> Optional[float]:
        if not self._store:
            return None
        v = self._store.get_meta("gdt_login_blocked_until")
        return float(v) if v else None

    def clear_login_block(self) -> None:
        if self._store:
            self._store.set_meta("gdt_login_blocked_until", None)

    # ---------------- HTTP

    def _headers(self, kind: str) -> dict:
        h = {
            "User-Agent": self._ua,
            "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
            "request-id": str(uuid.uuid4()),
        }
        if kind in ("captcha", "login"):
            h["Accept"] = "application/json, text/plain, */*"
            h["Referer"] = BASE + "/"
        if kind == "login":
            h["Origin"] = BASE
        if kind == "query":
            h["Accept"] = "application/json, text/plain, */*"
            h["Referer"] = BASE + "/tra-cuu/tra-cuu-hoa-don"
        if kind == "xml":
            h["Accept"] = "application/zip, application/xml, application/octet-stream, */*"
            h["Referer"] = BASE + "/tra-cuu/tra-cuu-hoa-don"
        if kind in ("query", "xml") and self._token:
            h["Authorization"] = f"Bearer {self._token}"
        return h

    async def _throttle(self) -> None:
        wait = self._last_request + self._min_delay - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_request = time.monotonic()

    async def _request(self, method: str, path: str, kind: str, **kw) -> httpx.Response:
        url = API + path
        # Không gửi lại lệnh đăng nhập khi mạng chập chờn: tránh tính 2 lần sai mật khẩu.
        network_retries = 0 if kind == "login" else 2
        for attempt in range(4):
            await self._throttle()
            try:
                resp = await self._client.request(method, url, headers=self._headers(kind), **kw)
            except httpx.TimeoutException as exc:
                if attempt < network_retries:
                    await asyncio.sleep(3 * (attempt + 1))
                    continue
                raise PortalUnavailable("Cổng thuế không phản hồi (quá thời gian chờ). Thử lại sau ít phút.") from exc
            except httpx.HTTPError as exc:
                if attempt < network_retries:
                    await asyncio.sleep(3 * (attempt + 1))
                    continue
                detail = str(exc) or exc.__class__.__name__
                raise PortalUnavailable(f"Không kết nối được cổng thuế ({detail}). Kiểm tra mạng Internet.") from exc
            if resp.status_code in (429, 503) and attempt < 3:
                retry_after = resp.headers.get("Retry-After", "")
                delay = float(retry_after) if retry_after.isdigit() else 10.0 * (attempt + 1)
                log.warning("Cổng thuế báo bận (HTTP %s), chờ %.0f giây", resp.status_code, delay)
                await asyncio.sleep(min(delay, 120))
                continue
            if resp.status_code == 403 and (WAF_SIGNATURE in fold(resp.text).lower() or kind in ("captcha", "login")):
                raise PortalBlocked(
                    "Cổng thuế chặn yêu cầu (HTTP 403, tường lửa). Nếu máy đang ở Việt Nam thì có thể cổng thuế "
                    "vừa đổi cách hoạt động — cần cập nhật chương trình."
                )
            return resp
        raise PortalUnavailable("Cổng thuế đang quá tải, thử lại sau.")

    @staticmethod
    def _message(resp: httpx.Response) -> str:
        try:
            data = resp.json()
            if isinstance(data, dict):
                return str(data.get("message") or data.get("error") or data.get("detail") or "")
        except ValueError:
            pass
        return resp.text[:300]

    # ---------------- đăng nhập

    async def get_captcha(self) -> Captcha:
        resp = await self._request("GET", "/captcha", "captcha")
        if resp.status_code != 200:
            raise PortalUnavailable(f"Không lấy được captcha (HTTP {resp.status_code}).")
        try:
            data = resp.json()
            return Captcha(key=str(data["key"]), svg=str(data["content"]))
        except (ValueError, KeyError) as exc:
            raise PortalUnavailable("Captcha cổng thuế trả về không đúng định dạng.") from exc

    def has_password(self) -> bool:
        return bool(self._password())

    def check_login_allowed(self) -> None:
        blocked = self.login_blocked_until()
        if blocked and blocked > time.time():
            raise LoginBlocked(
                "Lần trước cổng thuế báo sai mật khẩu nên chương trình tạm dừng đăng nhập để tránh bị khóa tài khoản. "
                "Sửa mật khẩu bằng thiet-lap.bat rồi gõ /dangnhaplai trên Telegram."
            )

    async def login(self, captcha: Captcha, answer: str) -> None:
        self.check_login_allowed()
        password = self._password()
        if not password:
            raise LoginRejected("Chưa lưu mật khẩu cổng thuế. Chạy thiet-lap.bat để nhập.")
        # Captcha cổng thuế chỉ gồm chữ IN HOA và số -> tự viết hoa (điện thoại hay tự viết thường)
        body = {"username": self.username, "password": password, "cvalue": answer.strip().upper(), "ckey": captcha.key}
        resp = await self._request("POST", "/security-taxpayer/authenticate", "login", json=body)
        token = None
        if resp.status_code == 200:
            try:
                data = resp.json()
                token = data.get("token") if isinstance(data, dict) else None
            except ValueError:
                token = None
        if token:
            self._token = token
            if self._store:
                self._store.set_meta("gdt_token", token)
            self.clear_login_block()
            log.info("Đăng nhập cổng thuế thành công")
            return
        message = self._message(resp)
        low = fold(message).lower()
        if "captcha" in low or "ma xac" in low or "ma kiem tra" in low or "ma bao mat" in low:
            raise CaptchaWrong("Mã captcha chưa đúng.")
        if "khoa" in low or "lock" in low:
            raise AccountLocked(f"Tài khoản cổng thuế đang bị khóa: {message}")
        if resp.status_code >= 500:
            raise PortalUnavailable(f"Cổng thuế lỗi khi đăng nhập (HTTP {resp.status_code}).")
        if self._store:
            self._store.set_meta("gdt_login_blocked_until", str(time.time() + 6 * 3600))
        raise LoginRejected(f"Cổng thuế từ chối đăng nhập: {message or 'HTTP ' + str(resp.status_code)}")

    # ---------------- tra cứu & tải XML

    def _require_token(self) -> None:
        if not self._token:
            raise SessionExpired("Chưa đăng nhập cổng thuế.")

    async def export_xml(self, ref: InvoiceRef) -> bytes:
        """Tải XML gốc của một hóa đơn; trả về nội dung file XML."""
        self._require_token()
        params = {"nbmst": ref.nbmst, "khhdon": ref.khhdon, "shdon": str(ref.shdon), "khmshdon": str(ref.khmshdon)}
        resp = await self._request("GET", f"/{ref.family}/invoices/export-xml", "xml", params=params)
        if resp.status_code == 401:
            self.forget_token()
            raise SessionExpired("Phiên đăng nhập cổng thuế đã hết hạn.")
        if resp.status_code != 200:
            message = self._message(resp)
            if "ton tai ho so goc" in fold(message).lower():
                raise NoOriginalXml("Cổng thuế không có hồ sơ XML gốc của hóa đơn này.")
            raise GdtError(f"Cổng thuế không trả XML (HTTP {resp.status_code}): {message}".strip())
        content = resp.content
        if content[:2] == b"PK":
            try:
                return xml_from_zip(content)
            except NotInvoiceXml as exc:
                raise GdtError(str(exc)) from exc
        if content.lstrip()[:1] == b"<":
            return content
        raise GdtError("Cổng thuế trả về dữ liệu không phải XML/ZIP — có thể cổng thuế đã đổi định dạng.")

    async def list_purchases(self, start: date, end: date) -> list[dict]:
        """Danh sách hóa đơn mua vào (loại thường, không gồm máy tính tiền) trong khoảng ngày."""
        self._require_token()
        rows: list[dict] = []
        for a, b in month_chunks(start, end):
            search = f"tdlap=ge={a:%d/%m/%Y}T00:00:00;tdlap=le={b:%d/%m/%Y}T23:59:59"
            state: Optional[str] = None
            seen: set[str] = set()
            while True:
                params = {"sort": "tdlap:desc", "size": "50", "search": search}
                if state:
                    params["state"] = state
                resp = await self._request("GET", "/query/invoices/purchase", "query", params=params)
                if resp.status_code == 401:
                    self.forget_token()
                    raise SessionExpired("Phiên đăng nhập cổng thuế đã hết hạn.")
                if resp.status_code != 200:
                    raise GdtError(f"Không lấy được danh sách hóa đơn (HTTP {resp.status_code}): {self._message(resp)}")
                data = resp.json()
                page = data.get("datas") or data.get("data") or []
                rows.extend(r for r in page if isinstance(r, dict))
                state = data.get("state")
                if not state or state in seen or not page:
                    break
                seen.add(state)
        return rows

    async def find_purchase(
        self, nbmst: str, shdon: Optional[int], ngay: Optional[date], tong_tien: Optional[int] = None, days: int = 2
    ) -> Optional[dict]:
        """Tìm 1 hóa đơn mua vào theo MST người bán + số (và ngày) — dùng khi ký hiệu đọc không ra/không khớp."""
        if ngay is None:
            return None
        rows = await self.list_purchases(ngay - timedelta(days=days), ngay + timedelta(days=days))
        candidates = [r for r in rows if str(r.get("nbmst", "")).strip() == nbmst]
        if shdon is not None:
            candidates = [r for r in candidates if str(r.get("shdon", "")).lstrip("0") == str(shdon)]
        if len(candidates) > 1 and tong_tien:
            by_total = [r for r in candidates if _close(r.get("tgtttbso"), tong_tien)]
            candidates = by_total or candidates
        return candidates[0] if len(candidates) == 1 else None


def _close(value, target: int) -> bool:
    try:
        return abs(float(value) - target) <= 1
    except (TypeError, ValueError):
        return False
