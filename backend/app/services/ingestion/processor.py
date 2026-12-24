"""File → normalized text segments (one segment per page when available).

Supported formats: PDF, DOCX and plain-text variants (txt, md, csv, ...).
The processor never sees tenant information — identity metadata comes from the
authenticated caller in the pipeline, never from the file itself.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re

from app.core.exceptions import AppError
from app.services.rag.base import ProcessedChunk

logger = logging.getLogger("securerag.processor")

MAX_PDF_PAGES = 500
MAX_EXTRACTED_CHARS = 2_000_000

# extension → handler
PLAIN_TEXT_EXTENSIONS = {"txt", "md", "markdown", "csv", "tsv", "log", "json", "yaml", "yml"}
SUPPORTED_EXTENSIONS = PLAIN_TEXT_EXTENSIONS | {"pdf", "docx"}

_TEXT_LIKE_CONTENT_TYPES = ("text/", "application/json", "application/xml")


def normalize_file_name(file_name: str) -> str:
    """Strip any path components a client may have sent."""
    return re.sub(r"[^\w.\- ]+", "_", (file_name or "").replace("\\", "/").split("/")[-1])[
        :400
    ] or "upload"


def file_extension(file_name: str) -> str:
    name = normalize_file_name(file_name)
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def is_supported(file_name: str, content_type: str | None = None) -> bool:
    extension = file_extension(file_name)
    if extension in SUPPORTED_EXTENSIONS:
        return True
    if extension:
        return False
    # no extension at all: only accept when the browser says it is text
    return not content_type or content_type.startswith(_TEXT_LIKE_CONTENT_TYPES)


def _normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).rstrip() for line in text.split("\n")]
    text = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _decode(content: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("latin-1")


class FileDocumentProcessor:
    """Implements :class:`DocumentProcessor` for the formats above."""

    async def process(
        self, *, document_id: str, file_name: str, content: bytes
    ) -> list[ProcessedChunk]:
        if not content:
            raise AppError("EMPTY_DOCUMENT", "The uploaded file is empty.")

        extension = file_extension(file_name)
        base_metadata = {"document_id": document_id, "filename": normalize_file_name(file_name)}

        if extension == "pdf":
            pages = await self._pdf_pages(content)
        elif extension == "docx":
            pages = await self._docx_pages(content)
        elif extension in PLAIN_TEXT_EXTENSIONS or not extension:
            pages = self._text_pages(content)
        else:
            raise AppError(
                "UNSUPPORTED_FILE_TYPE",
                f"Files of type '{extension}' are not supported. "
                "Supported formats: PDF, DOCX, TXT, MD, CSV, JSON.",
            )

        segments: list[ProcessedChunk] = []
        for page_number, text in pages:
            normalized = _normalize(text)
            if not normalized:
                continue
            segments.append(
                ProcessedChunk(
                    text=normalized,
                    metadata={**base_metadata, "page": page_number},
                )
            )
        if not segments:
            raise AppError(
                "EMPTY_DOCUMENT",
                "No extractable text was found in the uploaded file.",
            )
        return segments

    # ------------------------------------------------------------------ plain
    def _text_pages(self, content: bytes) -> list[tuple[int, str]]:
        # form-feed is the classic page separator for text exports
        pages = _decode(content).split("\f")
        return [(index + 1, page) for index, page in enumerate(pages)]

    # -------------------------------------------------------------------- pdf
    async def _pdf_pages(self, content: bytes) -> list[tuple[int, str]]:
        return await asyncio.to_thread(self._pdf_pages_sync, content)

    def _pdf_pages_sync(self, content: bytes) -> list[tuple[int, str]]:
        try:
            from pypdf import PdfReader
        except ImportError as exc:  # pragma: no cover - dependency is pinned
            raise AppError(
                "SERVICE_NOT_CONFIGURED", "PDF support requires the 'pypdf' package."
            ) from exc
        try:
            reader = PdfReader(io.BytesIO(content))
            if getattr(reader, "is_encrypted", False):
                decrypt_ok = False
                try:
                    decrypt_ok = bool(reader.decrypt(""))
                except Exception:  # noqa: BLE001 - treat decryption error as locked
                    decrypt_ok = False
                if not decrypt_ok:
                    raise AppError(
                        "DOCUMENT_UNREADABLE",
                        "The PDF is password protected and cannot be indexed.",
                    )
            if len(reader.pages) > MAX_PDF_PAGES:
                logger.warning(
                    "PDF has %d pages; indexing first %d pages only",
                    len(reader.pages),
                    MAX_PDF_PAGES,
                )
            total_pages = min(len(reader.pages), MAX_PDF_PAGES)
            pages: list[tuple[int, str]] = []
            extracted_chars = 0
            failed_pages = 0
            truncated_chars = False
            for index in range(total_pages):
                try:
                    text = reader.pages[index].extract_text() or ""
                except Exception:  # noqa: BLE001 - skip isolated bad page safely
                    failed_pages += 1
                    logger.warning("PDF page %d extraction failed", index + 1)
                    continue
                if text:
                    remaining = MAX_EXTRACTED_CHARS - extracted_chars
                    if remaining <= 0:
                        truncated_chars = True
                        break
                    if len(text) > remaining:
                        text = text[:remaining]
                        truncated_chars = True
                    extracted_chars += len(text)
                pages.append((index + 1, text))
            if truncated_chars:
                logger.warning(
                    "PDF text truncated at %d characters during indexing",
                    MAX_EXTRACTED_CHARS,
                )
            if total_pages > 0 and failed_pages == total_pages:
                raise AppError(
                    "DOCUMENT_UNREADABLE",
                    "The PDF could not be read. It may be corrupted or password protected.",
                )
            return pages
        except AppError:
            raise
        except Exception as exc:
            raise AppError(
                "DOCUMENT_UNREADABLE",
                "The PDF could not be read. It may be corrupted or password protected.",
            ) from exc

    # ------------------------------------------------------------------- docx
    async def _docx_pages(self, content: bytes) -> list[tuple[int, str]]:
        return await asyncio.to_thread(self._docx_pages_sync, content)

    def _docx_pages_sync(self, content: bytes) -> list[tuple[int, str]]:
        try:
            import docx  # python-docx
        except ImportError as exc:  # pragma: no cover - dependency is pinned
            raise AppError(
                "SERVICE_NOT_CONFIGURED", "DOCX support requires the 'python-docx' package."
            ) from exc
        try:
            document = docx.Document(io.BytesIO(content))
        except Exception as exc:
            raise AppError(
                "DOCUMENT_UNREADABLE",
                "The DOCX file could not be read. It may be corrupted.",
            ) from exc
        blocks = self._docx_blocks(document)
        core_title = (getattr(document.core_properties, "title", None) or "").strip()
        is_generic_title = bool(
            re.fullmatch(
                r"(?:document\s*\d*|untitled.*|microsoft word(?:\s*-.*)?|word document)",
                core_title,
                re.IGNORECASE,
            )
        )
        if (
            len(core_title) >= 3
            and not is_generic_title
            and (not blocks or core_title.casefold() not in blocks[0].casefold())
        ):
            blocks.insert(0, f"Title: {core_title}")
        # Walk the body in document order so paragraphs and tables keep their
        # relative position. ``document.paragraphs`` alone silently drops
        # table-only documents (and all table content).
        return [(1, "\n\n".join(blocks))]

    def _docx_blocks(self, document) -> list[str]:
        from docx.oxml.ns import qn
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        blocks: list[str] = []
        for child in document.element.body.iterchildren():
            if child.tag == qn("w:p"):
                text = Paragraph(child, document).text
            elif child.tag == qn("w:tbl"):
                text = self._docx_table_text(Table(child, document))
            else:
                continue
            if text.strip():
                blocks.append(text)
        return blocks

    @staticmethod
    def _docx_table_text(table) -> str:
        """Flatten a table into pipe-separated rows (merged cells once)."""
        rows: list[str] = []
        for row in table.rows:
            cells: list[str] = []
            seen: set[int] = set()
            for cell in row.cells:
                marker = id(cell._tc)
                if marker in seen:  # horizontally merged cell
                    continue
                seen.add(marker)
                text = re.sub(r"\s+", " ", cell.text).strip()
                cells.append(text)
            if any(cells):
                rows.append(" | ".join(cells))
        return "\n".join(rows)


__all__ = [
    "FileDocumentProcessor",
    "SUPPORTED_EXTENSIONS",
    "file_extension",
    "is_supported",
    "normalize_file_name",
]
