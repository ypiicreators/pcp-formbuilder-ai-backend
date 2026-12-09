"""
Pull embedded images out of a .docx in document order.

Word files are ZIP packages. Screenshots live in word/media/; the body XML
references them via relationship ids. We walk those blips in reading order so
Screenshot 1 is image 1 for the vision model.

Unsupported drawings (EMF/WMF, linked files) are skipped — Claude only accepts
PNG/JPEG/GIF/WebP.
"""

from __future__ import annotations

import zipfile
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET

from app.providers.base import Attachment

_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"

_IMAGE_EXT_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def extract_docx_images(data: bytes) -> list[Attachment]:
    """
    Return embedded raster images in the order they appear in the document body.

    Empty / invalid packages return []. Does not raise for a valid doc with no
    pictures.
    """
    try:
        zf = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile:
        return []

    try:
        try:
            rels_xml = zf.read("word/_rels/document.xml.rels")
            body_xml = zf.read("word/document.xml")
        except KeyError:
            return []

        id_to_part = _relationship_targets(rels_xml)
        embeds: list[str] = []
        root = ET.fromstring(body_xml)
        for blip in root.iter(_BLIP):
            rid = blip.attrib.get(_EMBED)
            if not rid:
                continue
            embeds.append(rid)

        out: list[Attachment] = []
        for i, rid in enumerate(embeds, start=1):
            part = id_to_part.get(rid)
            if not part:
                continue
            zip_name = _zip_name_for_part(part)
            ext = Path(zip_name).suffix.lower()
            ctype = _IMAGE_EXT_TYPES.get(ext)
            if not ctype:
                continue
            try:
                raw = zf.read(zip_name)
            except KeyError:
                continue
            if not raw:
                continue
            out.append(
                Attachment(
                    filename=f"screenshot-{i}{ext}",
                    content_type=ctype,
                    data=raw,
                )
            )
        return out
    finally:
        zf.close()


def _relationship_targets(rels_xml: bytes) -> dict[str, str]:
    root = ET.fromstring(rels_xml)
    mapping: dict[str, str] = {}
    for rel in root:
        if not rel.tag.endswith("Relationship"):
            continue
        rid = rel.attrib.get("Id")
        target = rel.attrib.get("Target")
        if rid and target:
            mapping[rid] = target
    return mapping


def _zip_name_for_part(target: str) -> str:
    """Resolve a relationship Target (often `media/image1.png`) to a zip path."""
    t = target.replace("\\", "/").lstrip("/")
    if t.startswith("word/"):
        return t
    return "word/" + t.lstrip("/")
