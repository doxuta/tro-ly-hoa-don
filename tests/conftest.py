import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# PDF hóa đơn thật để test: chép vào tests/fixtures/hoa-don-mau.pdf (đã .gitignore, không lên git)
# hoặc đặt biến TLHD_SAMPLE_PDF. Không có thì các test dùng PDF thật sẽ bỏ qua.
SAMPLE_PDF = Path(os.environ.get("TLHD_SAMPLE_PDF", str(ROOT / "tests" / "fixtures" / "hoa-don-mau.pdf")))


@pytest.fixture
def sample_pdf() -> bytes:
    if not SAMPLE_PDF.exists():
        pytest.skip("Không có PDF hóa đơn mẫu (đặt TLHD_SAMPLE_PDF)")
    return SAMPLE_PDF.read_bytes()


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    from trolyhoadon.config import load_config

    monkeypatch.setenv("TLHD_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        '[business]\ntax_code = "8000000001"\n[folders]\nroot = "%s"\n' % (tmp_path / "HoaDon").as_posix(),
        encoding="utf-8",
    )
    c = load_config(tmp_path / "config.toml")
    c.ensure_dirs()
    return c
