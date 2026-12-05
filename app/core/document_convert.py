"""
DOCX text extraction for document-mode generation.

Claude reads PDF, PNG, JPEG, and plain text natively over the API, but it CANNOT
read raw Office formats (.docx) — those are ZIP-compressed XML that arrive as
binary garbage. So before a DOCX reaches the provider we extract its text HERE,
in pure Python, and send that text instead (via the text-fallback doc prompt).

Why extraction rather than DOCX->PDF conversion: converting needs a headless
LibreOffice binary on the host, which is a fragile deployment dependency. Our
form documents are digital Word files with a real text layer (not scans), and
they're defined by a TABLE of fields/labels/types — so walking the document in
order and rendering its tables as readable rows preserves exactly what the model
needs, with only a pip dependency (`python-docx`) and no system binary.

This module is deliberately self-contained: bytes in, text out. It knows nothing
about the LLM, the form schema, or FastAPI.
"""

from __future__ import annotations

import io
import re
from pathlib import Path

#: MIME types we treat as "Word document -> extract text".
DOCX_CONTENT_TYPES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",  # .docx
}

#: Filename extensions that map to DOCX extraction (fallback when the browser
#: sends a generic content type like application/octet-stream).
DOCX_EXTENSIONS = {".docx"}

PDF_CONTENT_TYPES = {"application/pdf"}
PDF_EXTENSIONS = {".pdf"}


PDF_PASSWORD_PROTECTED_MESSAGE = (
    "This PDF is password-protected. Unlock it and upload it again."
)


class DocumentConversionError(Exception):
    """Raised when a Word document cannot be read / has no extractable text."""


def is_pdf(filename: str | None, content_type: str | None) -> bool:
    """True if this upload is a PDF."""
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype in PDF_CONTENT_TYPES:
        return True
    ext = Path(filename or "").suffix.lower()
    return ext in PDF_EXTENSIONS


def is_docx(filename: str | None, content_type: str | None) -> bool:
    """True if this upload is a Word document we should extract text from."""
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype in DOCX_CONTENT_TYPES:
        return True
    ext = Path(filename or "").suffix.lower()
    return ext in DOCX_EXTENSIONS


def extract_docx_text(data: bytes) -> str:
    """
    Extract readable text from DOCX bytes, preserving reading order and tables.

    Walks the document body in document order so paragraphs and tables interleave
    the way they appear on the page. Tables — which is where form fields usually
    live — are rendered as pipe-delimited rows so the label/type/validation
    columns stay aligned for the model.

    Raises DocumentConversionError if python-docx is unavailable, the file isn't a
    valid DOCX, or it contains no extractable text.
    """
    try:
        import docx  # python-docx
        from docx.document import Document as _Document
        from docx.oxml.table import CT_Tbl
        from docx.oxml.text.paragraph import CT_P
        from docx.table import Table, _Cell
        from docx.text.paragraph import Paragraph
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise DocumentConversionError(
            "Word document support is not installed on the server "
            "(missing python-docx). Please upload a PDF instead, or ask an "
            "administrator to install the dependency."
        ) from exc

    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:  # invalid/corrupt DOCX, wrong format, etc.
        raise DocumentConversionError(
            "Could not read the Word document — it may be corrupt or not a valid "
            ".docx file. Please upload a PDF instead."
        ) from exc

    def _iter_block_items(parent):
        """Yield Paragraph and Table children of `parent` in document order."""
        if isinstance(parent, _Document):
            parent_elm = parent.element.body
        elif isinstance(parent, _Cell):
            parent_elm = parent._tc
        else:  # pragma: no cover - defensive
            parent_elm = parent.element

        for child in parent_elm.iterchildren():
            if isinstance(child, CT_P):
                yield Paragraph(child, parent)
            elif isinstance(child, CT_Tbl):
                yield Table(child, parent)

    def _cell_lines(cell) -> list[str]:
        """Keep soft line-breaks inside a cell (one field name per line)."""
        raw = (cell.text or "").replace("\r\n", "\n").replace("\r", "\n")
        lines = [" ".join(part.split()) for part in raw.split("\n")]
        return [line for line in lines if line] or [""]

    def _is_catalog_header(cells: list[str]) -> bool:
        """Service Name | Section Name | Field Name — not Field Name | Type | ..."""
        norm = [re.sub(r"[^a-z0-9]", "", (c or "").lower()) for c in cells]
        has_section = any("section" in c for c in norm)
        has_field = any("fieldname" in c or c in {"field", "fields"} for c in norm)
        has_type = any(c in {"type", "fieldtype"} for c in norm)
        return has_section and has_field and not has_type

    def _render_table(table) -> str:
        rows_out: list[str] = []
        catalog = False
        for ri, row in enumerate(table.rows):
            per_cell = [_cell_lines(c) for c in row.cells]
            flat = [lines[0] if len(lines) == 1 else " ".join(lines) for lines in per_cell]
            if ri == 0:
                catalog = _is_catalog_header(flat)
            if catalog:
                # Repeat service/section on every field line so the parser sees
                # one field per row instead of a collapsed blob.
                height = max(len(lines) for lines in per_cell)
                for i in range(height):
                    cells = []
                    for lines in per_cell:
                        if i < len(lines):
                            cells.append(lines[i])
                        elif len(lines) == 1:
                            cells.append(lines[0])
                        else:
                            cells.append("")
                    if any(cells):
                        rows_out.append(" | ".join(cells))
                continue
            cells = [" ".join(lines) if any(lines) else "" for lines in per_cell]
            if any(cells):
                rows_out.append(" | ".join(cells))
        return "\n".join(rows_out)

    lines: list[str] = []
    for block in _iter_block_items(document):
        if isinstance(block, Paragraph):
            text = " ".join(block.text.split())
            if text:
                lines.append(text)
        elif isinstance(block, Table):
            rendered = _render_table(block)
            if rendered:
                lines.append(rendered)

    result = "\n".join(lines).strip()
    if not result:
        raise DocumentConversionError(
            "The Word document appears to contain no readable text (it may be "
            "image-only). Please upload it as a PDF instead."
        )
    return result


def extract_pdf_text(data: bytes) -> str:
    """
    Extract text from a digital PDF (text layer). Used for the same pipe-table
    spec fast path as DOCX. Falls back to native PDF attachment when extraction fails.
    """
    try:
        import fitz  # PyMuPDF
    except ImportError as exc:  # pragma: no cover
        raise DocumentConversionError(
            "PDF text extraction is not installed (missing pymupdf). "
            "Upload DOCX or ask an administrator to install pymupdf."
        ) from exc

    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        msg = str(exc).lower()
        if "password" in msg or "encrypt" in msg:
            raise DocumentConversionError(PDF_PASSWORD_PROTECTED_MESSAGE) from exc
        raise DocumentConversionError(
            "Could not read the PDF — it may be corrupt or password-protected."
        ) from exc

    if getattr(doc, "needs_pass", False):
        doc.close()
        raise DocumentConversionError(PDF_PASSWORD_PROTECTED_MESSAGE)

    lines: list[str] = []
    try:
        for page in doc:
            text = page.get_text("text") or ""
            for raw in text.splitlines():
                line = " ".join(raw.split())
                if line:
                    lines.append(line)
    finally:
        doc.close()

    result = "\n".join(lines).strip()
    if not result:
        raise DocumentConversionError(
            "The PDF has no extractable text (it may be scanned). "
            "Use a text-based PDF or upload DOCX."
        )
    return result
