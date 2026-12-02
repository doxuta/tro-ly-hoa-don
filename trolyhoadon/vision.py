"""Đọc ảnh chụp hóa đơn (hoặc PDF scan) bằng AI (Claude API).

Chỉ dùng để lấy vài thông tin định danh (MST người bán, ký hiệu, số...). File XML
thật vẫn luôn được tải từ cổng thuế, nên AI đọc sai sẽ bị phát hiện khi đối chiếu.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
from datetime import date
from typing import Optional

from .extract_text import parse_vn_amount
from .models import ExtractedInvoice, normalize_mst, split_ky_hieu

log = logging.getLogger(__name__)

MAX_SIDE = 2000

PROMPT = """Đây là ảnh một hóa đơn điện tử Việt Nam (bản thể hiện). Hãy chép CHÍNH XÁC từng ký tự các trường sau và chỉ trả về một đối tượng JSON, không giải thích:
{
  "seller_name": "tên đơn vị bán",
  "seller_mst": "mã số thuế người bán",
  "buyer_mst": "mã số thuế người mua",
  "ky_hieu": "ký hiệu hóa đơn, gồm cả ký hiệu mẫu số nếu có, ví dụ 1C26TYY",
  "mau_so": "ký hiệu mẫu số nếu in riêng, ví dụ 1",
  "so_hoa_don": "số hóa đơn",
  "ngay_lap": "YYYY-MM-DD",
  "ma_cqt": "mã của cơ quan thuế",
  "ma_tra_cuu": "mã tra cứu / mã bí mật",
  "link_tra_cuu": "địa chỉ trang tra cứu",
  "tong_tien_thanh_toan": 0
}
Trường nào không thấy rõ thì để null, tuyệt đối không đoán. tong_tien_thanh_toan là số nguyên (đồng)."""


class VisionUnavailable(RuntimeError):
    pass


def prepare_image(data: bytes) -> tuple[bytes, str]:
    """Chuẩn hóa ảnh (HEIC/PNG/JPG...) thành JPEG vừa kích thước."""
    try:
        import pillow_heif  # type: ignore

        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    from PIL import Image, ImageOps

    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    w, h = img.size
    scale = min(1.0, MAX_SIDE / max(w, h))
    if scale < 1.0:
        img = img.resize((round(w * scale), round(h * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue(), "image/jpeg"


def _parse_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("AI không trả về JSON")
    return json.loads(m.group(0))


def to_extracted(data: dict) -> ExtractedInvoice:
    inv = ExtractedInvoice(nguon="anh")
    inv.seller_name = (data.get("seller_name") or None) and str(data["seller_name"]).strip()
    inv.seller_mst = normalize_mst(data.get("seller_mst"))
    inv.buyer_mst = normalize_mst(data.get("buyer_mst"))
    khms, khhd = split_ky_hieu(data.get("ky_hieu"))
    inv.khhdon = khhd
    mau_so = str(data.get("mau_so") or "").strip()
    if khms is None and re.fullmatch(r"0?[1-9]", mau_so):
        khms = int(mau_so)
    inv.khmshdon = khms if khms is not None else (1 if khhd else None)
    so = re.sub(r"\D", "", str(data.get("so_hoa_don") or ""))
    inv.shdon = int(so) if so else None
    ngay = str(data.get("ngay_lap") or "")
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", ngay)
    if m:
        try:
            inv.ngay_lap = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    cqt = re.sub(r"\s", "", str(data.get("ma_cqt") or "")).upper()
    inv.ma_cqt = cqt or None
    inv.ma_tra_cuu = (str(data.get("ma_tra_cuu")).strip() or None) if data.get("ma_tra_cuu") else None
    inv.link_tra_cuu = (str(data.get("link_tra_cuu")).strip() or None) if data.get("link_tra_cuu") else None
    total = data.get("tong_tien_thanh_toan")
    if isinstance(total, (int, float)) and not isinstance(total, bool):
        inv.tong_tien = int(round(total)) or None
    elif isinstance(total, str) and total.strip():
        inv.tong_tien = parse_vn_amount(re.sub(r"[^\d.,]", "", total))
    return inv


class VisionExtractor:
    def __init__(self, api_key: Optional[str], model: str):
        self.api_key = api_key
        self.model = model

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    async def extract(self, image: bytes) -> ExtractedInvoice:
        if not self.api_key:
            raise VisionUnavailable(
                "Chưa cài khóa API để đọc ảnh chụp. Mẹ gửi file PDF hoặc XML giúp nhé."
            )
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover
            raise VisionUnavailable("Thiếu thư viện anthropic.") from exc

        jpeg, media_type = prepare_image(image)
        client = anthropic.AsyncAnthropic(api_key=self.api_key)
        message = await client.messages.create(
            model=self.model,
            max_tokens=800,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {"type": "base64", "media_type": media_type, "data": base64.b64encode(jpeg).decode()},
                        },
                        {"type": "text", "text": PROMPT},
                    ],
                }
            ],
        )
        text = "".join(getattr(block, "text", "") for block in message.content)
        log.debug("AI đọc ảnh trả về: %s", text)
        return to_extracted(_parse_json(text))
