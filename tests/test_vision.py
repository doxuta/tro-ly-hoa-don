import io
import json
from datetime import date
from types import SimpleNamespace

import pytest

from trolyhoadon.vision import VisionExtractor, VisionUnavailable, prepare_image, to_extracted


def test_to_extracted_normalizes_model_output():
    inv = to_extracted({
        "seller_name": "CÔNG TY TNHH DƯỢC PHẨM MẪU", "seller_mst": "0300 123 456", "buyer_mst": None,
        "ky_hieu": "1C26TAA", "so_hoa_don": "00000789", "ngay_lap": "2026-11-30",
        "ma_cqt": "0026ABCDEF 0123456789ABCDEF01234567", "ma_tra_cuu": "MATRACUU01",
        "tong_tien_thanh_toan": 1234567.0,
    })
    assert inv.ref().key == "0300123456|1|C26TAA|789"
    assert inv.ngay_lap == date(2026, 11, 30) and inv.tong_tien == 1234567
    assert inv.ma_cqt == "0026ABCDEF0123456789ABCDEF01234567"
    assert to_extracted({"tong_tien_thanh_toan": "1.234.567"}).tong_tien == 1234567
    sep = to_extracted({"ky_hieu": "C26TAB", "mau_so": "2", "so_hoa_don": "15"})
    assert (sep.khmshdon, sep.khhdon, sep.shdon) == (2, "C26TAB", 15)


def test_prepare_image_downscales_large_photo():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (4000, 3000), (255, 255, 255, 255)).save(buf, format="PNG")
    jpeg, media = prepare_image(buf.getvalue())
    img = Image.open(io.BytesIO(jpeg))
    assert media == "image/jpeg" and max(img.size) == 2000


@pytest.mark.asyncio
async def test_extract_calls_claude_with_image(monkeypatch):
    calls = {}

    class FakeMessages:
        async def create(self, **kw):
            calls.update(kw)
            text = "Kết quả:\n" + json.dumps({"seller_mst": "0300123456", "ky_hieu": "1C26TAA", "so_hoa_don": "789"})
            return SimpleNamespace(content=[SimpleNamespace(text=text)])

    class FakeClient:
        def __init__(self, api_key):
            self.messages = FakeMessages()

    import anthropic

    monkeypatch.setattr(anthropic, "AsyncAnthropic", FakeClient)
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (800, 600), "white").save(buf, format="JPEG")
    inv = await VisionExtractor("sk-test", "claude-sonnet-5-5").extract(buf.getvalue())
    assert inv.ref().shdon == 789 and inv.nguon == "anh"
    content = calls["messages"][0]["content"]
    assert calls["model"] == "claude-sonnet-5-5" and content[0]["type"] == "image"


@pytest.mark.asyncio
async def test_no_key_gives_friendly_message():
    with pytest.raises(VisionUnavailable):
        await VisionExtractor(None, "x").extract(b"\xff\xd8\xff")
