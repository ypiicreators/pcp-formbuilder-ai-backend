from io import BytesIO

from PIL import Image

from app.core.image_optimize import optimize_screenshot_attachments
from app.providers.base import Attachment

_TINY_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082"
)


def _jpeg(w: int, h: int, *, color: tuple[int, int, int] = (40, 80, 120)) -> bytes:
    im = Image.new("RGB", (w, h), color)
    buf = BytesIO()
    im.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def test_skips_tiny_logo_when_a_real_screenshot_exists():
    logo = Attachment("logo.png", "image/png", _TINY_PNG)
    form = Attachment("form.jpg", "image/jpeg", _jpeg(1600, 900))
    out, notes = optimize_screenshot_attachments([logo, form])
    assert len(out) == 1
    assert out[0].content_type == "image/jpeg"
    assert len(out[0].data) < len(form.data)
    assert any("skipped 1" in n for n in notes)


def test_keeps_only_tiny_image_so_tests_and_odd_docs_still_work():
    tiny = Attachment("screenshot-1.png", "image/png", _TINY_PNG)
    out, _notes = optimize_screenshot_attachments([tiny])
    assert len(out) == 1
