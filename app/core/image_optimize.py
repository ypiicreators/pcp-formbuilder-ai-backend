"""Shrink Word screenshots before they go to the vision model.

Anthropic bills images by pixel tiles. Full-size PNG screenshots are the
dominant cost on screenshot Word files. We drop tiny logos when other images
remain, downscale the rest, and re-encode as JPEG.
"""

from __future__ import annotations

import logging
from io import BytesIO

from app.config import get_settings
from app.providers.base import Attachment

logger = logging.getLogger("app.core.image_optimize")

try:
    from PIL import Image
except ImportError:  # pragma: no cover - runtime optional until pillow is installed
    Image = None  # type: ignore[misc, assignment]


def optimize_screenshot_attachments(
    images: list[Attachment],
) -> tuple[list[Attachment], list[str]]:
    """Return (kept images, human notes). Never returns an empty list if input was non-empty."""
    if not images:
        return [], []
    notes: list[str] = []
    if Image is None:
        notes.append("Pillow is not installed; screenshot images were not resized.")
        return images, notes

    settings = get_settings()
    max_edge = max(256, int(settings.doc_screenshot_max_edge_px))
    min_edge = max(1, int(settings.doc_screenshot_min_edge_px))
    min_bytes = max(0, int(settings.doc_screenshot_min_bytes))
    quality = min(95, max(40, int(settings.doc_screenshot_jpeg_quality)))

    sized: list[tuple[Attachment, int, int]] = []
    for att in images:
        try:
            with Image.open(BytesIO(att.data)) as im:
                w, h = im.size
        except Exception:
            sized.append((att, 0, 0))
            continue
        sized.append((att, w, h))

    keep_idx = [
        i
        for i, (att, w, h) in enumerate(sized)
        if _keep_image(att, w, h, min_edge=min_edge, min_bytes=min_bytes)
    ]
    skipped = len(images) - len(keep_idx)
    if not keep_idx:
        keep_idx = list(range(len(images)))
        skipped = 0

    out: list[Attachment] = []
    bytes_in = 0
    bytes_out = 0
    for i in keep_idx:
        att, w, h = sized[i]
        bytes_in += len(att.data)
        resized = _to_jpeg(att, max_edge=max_edge, quality=quality)
        bytes_out += len(resized.data)
        out.append(resized)

    notes.append(
        f"Screenshot images: {len(images)} in → {len(out)} sent "
        f"({bytes_in} → {bytes_out} bytes"
        + (f", skipped {skipped} tiny/logo" if skipped else "")
        + ")."
    )
    logger.info(
        "screenshot_optimize: in=%d bytes=%d -> kept=%d bytes=%d skipped=%d max_edge=%d",
        len(images),
        bytes_in,
        len(out),
        bytes_out,
        skipped,
        max_edge,
    )
    return out, notes


def _keep_image(
    att: Attachment, w: int, h: int, *, min_edge: int, min_bytes: int
) -> bool:
    if w > 0 and h > 0 and max(w, h) < min_edge:
        return False
    if min_bytes and len(att.data) < min_bytes and max(w, h) < min_edge * 2:
        return False
    return True


def _to_jpeg(att: Attachment, *, max_edge: int, quality: int) -> Attachment:
    try:
        with Image.open(BytesIO(att.data)) as im:
            im = im.convert("RGB")
            w, h = im.size
            if max(w, h) > max_edge:
                im.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            buf = BytesIO()
            im.save(buf, format="JPEG", quality=quality, optimize=True)
            stem = (att.filename or "screenshot").rsplit(".", 1)[0]
            return Attachment(
                filename=f"{stem}.jpg",
                content_type="image/jpeg",
                data=buf.getvalue(),
            )
    except Exception as exc:
        logger.warning("screenshot_optimize: keep original %s (%s)", att.filename, exc)
        return att
