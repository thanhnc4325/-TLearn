"""Extracts per-page text (+ rendered page images) from uploaded slide decks,
and splits page text into token-bounded chunks for embedding (RAG)."""

import hashlib
from dataclasses import dataclass

import fitz  # PyMuPDF
import tiktoken

from app.models.enums import SlideFileType

CHUNK_TOKENS = 500
CHUNK_OVERLAP_TOKENS = 50
_encoding = tiktoken.get_encoding("cl100k_base")


@dataclass
class ExtractedPage:
    page_number: int
    title: str
    extracted_text: str
    image_bytes: bytes | None


@dataclass
class TextChunk:
    text: str
    content_hash: str


def extract_pages(*, file_bytes: bytes, file_type: SlideFileType) -> list[ExtractedPage]:
    if file_type == SlideFileType.PDF:
        return _extract_pdf(file_bytes)
    if file_type == SlideFileType.PPTX:
        return _extract_pptx(file_bytes)
    if file_type == SlideFileType.MD:
        return _extract_markdown(file_bytes)
    raise ValueError(f"Unsupported slide file type: {file_type}")


def _extract_pdf(file_bytes: bytes) -> list[ExtractedPage]:
    pages: list[ExtractedPage] = []
    with fitz.open(stream=file_bytes, filetype="pdf") as doc:
        for index, page in enumerate(doc):
            text = page.get_text("text").strip()
            pixmap = page.get_pixmap(dpi=150)
            title = _first_line(text) or f"Slide {index + 1}"
            pages.append(
                ExtractedPage(
                    page_number=index + 1,
                    title=title,
                    extracted_text=text,
                    image_bytes=pixmap.tobytes("png"),
                )
            )
    return pages


def _extract_pptx(file_bytes: bytes) -> list[ExtractedPage]:
    from io import BytesIO

    from pptx import Presentation

    prs = Presentation(BytesIO(file_bytes))
    pages: list[ExtractedPage] = []
    for index, slide in enumerate(prs.slides):
        lines = [
            shape.text_frame.text
            for shape in slide.shapes
            if shape.has_text_frame and shape.text_frame.text.strip()
        ]
        text = "\n".join(lines).strip()
        pages.append(
            ExtractedPage(
                page_number=index + 1,
                title=_first_line(text) or f"Slide {index + 1}",
                extracted_text=text,
                image_bytes=None,
            )
        )
    return pages


def _extract_markdown(file_bytes: bytes) -> list[ExtractedPage]:
    raw = file_bytes.decode("utf-8")
    # Pages are separated by a horizontal rule ("---") on its own line.
    raw_pages = [p.strip() for p in raw.split("\n---\n") if p.strip()]
    pages = []
    for index, text in enumerate(raw_pages):
        pages.append(
            ExtractedPage(
                page_number=index + 1,
                title=_first_line(text) or f"Slide {index + 1}",
                extracted_text=text,
                image_bytes=None,
            )
        )
    return pages


def _first_line(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip().lstrip("#").strip()
        if stripped:
            return stripped[:255]
    return ""


def chunk_text(text: str) -> list[TextChunk]:
    """Sliding-window chunking bounded to a single page (citations must
    resolve to exactly one page number)."""
    tokens = _encoding.encode(text)
    if not tokens:
        return []

    chunks: list[TextChunk] = []
    start = 0
    step = CHUNK_TOKENS - CHUNK_OVERLAP_TOKENS
    while start < len(tokens):
        window = tokens[start : start + CHUNK_TOKENS]
        chunk_str = _encoding.decode(window).strip()
        if chunk_str:
            chunks.append(TextChunk(text=chunk_str, content_hash=hash_chunk(chunk_str)))
        if start + CHUNK_TOKENS >= len(tokens):
            break
        start += step
    return chunks


def hash_chunk(text: str) -> str:
    normalized = " ".join(text.split()).lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
