"""PDF Processor — extract titles, headers, and highlight annotations.

Uses PyMuPDF (``fitz``) to parse each page of a PDF and return a structured
intermediate representation suitable for downstream formatting.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from pathlib import Path
from typing import Optional

import fitz  # PyMuPDF


@dataclasses.dataclass
class HighlightAnnotation:
    """A single highlight annotation extracted from a PDF."""

    text: str
    page: int
    coordinates: dict  # {"x0": float, "y0": float, "x1": float, "y1": float}


@dataclasses.dataclass
class HeadingEntry:
    """A title or header with its vertical position on the page."""

    text: str
    level: int  # 1 = Part (#), 2 = Chapter (##), 3 = Section (###), 4 = Subsection (####)
    y_pos: float = 0.0  # vertical position on page (top of heading)
    source_page: int = 0  # original page number (used for cross-chunk sorting)


@dataclasses.dataclass
class PageData:
    """Extracted data for a single PDF page."""

    page: int
    titles: list[str] = dataclasses.field(default_factory=list)
    headers: list[str] = dataclasses.field(default_factory=list)
    headings: list[HeadingEntry] = dataclasses.field(default_factory=list)
    highlights: list[HighlightAnnotation] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class PageText:
    """Full text content of a single PDF page with heading context."""

    page: int
    headings: list[HeadingEntry] = dataclasses.field(default_factory=list)
    text: str = ""


# ---------------------------------------------------------------------------
# Bookmark-based heading extraction
# ---------------------------------------------------------------------------

def _build_bookmark_index(doc: fitz.Document) -> dict[int, list[HeadingEntry]]:
    """Build a per-page heading index from the PDF bookmarks (outline/TOC).

    Returns a dict mapping 1-indexed page numbers to a list of
    :class:`HeadingEntry` with resolved y-positions.
    Bookmark levels map directly to heading levels:
    L1 (Parts) → 1, L2 (Chapters) → 2, L3 (Sections) → 3, L4+ → 4.
    """
    toc = doc.get_toc()  # list of [level, title, page_number]
    if not toc:
        return {}

    index: dict[int, list[HeadingEntry]] = {}
    for level, bm_title, page_num in toc:
        bm_title = bm_title.strip()
        if not bm_title:
            continue

        heading_level = min(level, 4)

        # Resolve y-position by searching for the heading text on the page.
        y_pos = 0.0
        try:
            page = doc[page_num - 1]  # 0-indexed
            results = page.search_for(bm_title)
            if results:
                y_pos = results[0].y0
        except (IndexError, ValueError):
            pass

        entry = HeadingEntry(text=bm_title, level=heading_level, y_pos=y_pos, source_page=page_num)
        index.setdefault(page_num, []).append(entry)

    return index


def _active_headings_before(
    doc: fitz.Document,
    page_start: int,
) -> tuple[Optional[str], list[str]]:
    """Return the most recent chapter title and section headers before *page_start*.

    Scans bookmarks to find the active chapter/section context so that
    ``--pages 30-50`` still knows it's inside "Chapter 1".

    Returns ``(title, headers)`` — title may be None.
    """
    toc = doc.get_toc()
    if not toc:
        return None, []

    active_title: Optional[str] = None
    active_headers: list[str] = []

    for level, text, page_num in toc:
        if page_num >= page_start:
            break
        text = text.strip()
        if not text:
            continue
        if level <= 2:
            active_title = text
            active_headers = []
        else:
            active_headers.append(text)

    return active_title, active_headers


# ---------------------------------------------------------------------------
# Font-size-based heading extraction (fallback)
# ---------------------------------------------------------------------------


def _classify_text_blocks(page: fitz.Page) -> tuple[list[str], list[str]]:
    """Classify text blocks on a page into titles and headers by font size.

    Returns ``(titles, headers)`` where *titles* are blocks whose font size is
    strictly larger than the most common (body) font size, and *headers* are
    blocks with the second-largest font size above the body size.
    """
    blocks = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)["blocks"]

    # Collect (text, max_font_size) for each block that contains text lines.
    sized_texts: list[tuple[str, float]] = []
    for block in blocks:
        if block.get("type") != 0:  # skip image blocks
            continue
        max_size = 0.0
        full_text_parts: list[str] = []
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                span_text = span.get("text", "").strip()
                if span_text:
                    full_text_parts.append(span_text)
                    if span["size"] > max_size:
                        max_size = span["size"]
        full_text = " ".join(full_text_parts).strip()
        if full_text and max_size > 0:
            sized_texts.append((full_text, max_size))

    if not sized_texts:
        return [], []

    # Identify body text as the most frequently used font size.
    from collections import Counter
    size_counts = Counter(round(s, 1) for _, s in sized_texts)
    body_size = size_counts.most_common(1)[0][0]

    # Heading sizes are those strictly larger than body text.
    heading_sizes = sorted(
        {round(s, 1) for _, s in sized_texts if round(s, 1) > body_size},
        reverse=True,
    )

    if not heading_sizes:
        return [], []  # No font sizes above body → nothing to classify

    title_size = heading_sizes[0]
    header_size = heading_sizes[1] if len(heading_sizes) > 1 else None

    titles = [t for t, s in sized_texts if round(s, 1) == title_size]
    headers = (
        [t for t, s in sized_texts if round(s, 1) == header_size]
        if header_size is not None
        else []
    )

    return titles, headers


def _extract_highlights(page: fitz.Page, page_number: int) -> list[HighlightAnnotation]:
    """Extract highlight annotations from *page*."""
    highlights: list[HighlightAnnotation] = []
    for annot in page.annots() or []:
        if annot.type[0] != fitz.PDF_ANNOT_HIGHLIGHT:
            continue

        # Get the rectangle of the annotation and extract text within it.
        rect = annot.rect
        text = page.get_textbox(rect).strip()
        if not text:
            # Fallback: use the annotation's info content if textbox is empty.
            text = (annot.info.get("content") or "").strip()
        if text:
            highlights.append(
                HighlightAnnotation(
                    text=text,
                    page=page_number,
                    coordinates={
                        "x0": round(rect.x0, 2),
                        "y0": round(rect.y0, 2),
                        "x1": round(rect.x1, 2),
                        "y1": round(rect.y1, 2),
                    },
                )
            )
    return highlights


def _headings_for_page(
    bookmark_index: dict[int, list[HeadingEntry]],
    page_num: int,
) -> tuple[list[str], list[str], list[HeadingEntry]]:
    """Return (titles, headers, headings) for a page from the bookmark index."""
    entries = bookmark_index.get(page_num, [])
    titles = [e.text for e in entries if e.level <= 2]
    headers = [e.text for e in entries if e.level >= 3]
    return titles, headers, list(entries)


def process_pdf(pdf_path: Path) -> list[PageData]:
    """Parse *pdf_path* and return a list of :class:`PageData` objects.

    Each entry contains titles, headers, and highlight annotations for one page.
    Uses PDF bookmarks when available; falls back to font-size classification.
    """
    doc = fitz.open(str(pdf_path))
    bookmark_index = _build_bookmark_index(doc)
    use_bookmarks = bool(bookmark_index)
    pages: list[PageData] = []

    try:
        for page_number in range(len(doc)):
            page = doc[page_number]
            page_num = page_number + 1  # 1-indexed

            if use_bookmarks:
                titles, headers, headings = _headings_for_page(bookmark_index, page_num)
            else:
                titles, headers = _classify_text_blocks(page)
                headings = (
                    [HeadingEntry(t, 1) for t in titles]
                    + [HeadingEntry(h, 2) for h in headers]
                )

            highlights = _extract_highlights(page, page_num)

            pages.append(
                PageData(
                    page=page_num,
                    titles=titles,
                    headers=headers,
                    headings=headings,
                    highlights=highlights,
                )
            )
    finally:
        doc.close()

    return pages


def process_pdf_chunked(
    pdf_path: Path,
    chunk_size: int = 10,
    page_start: int = 1,
    page_end: Optional[int] = None,
) -> Iterator[list[PageData]]:
    """Yield chunks of :class:`PageData` from *pdf_path*.

    Each yielded list contains up to *chunk_size* pages.  The caller can
    process each chunk independently (merge highlights, format with AI, write)
    before moving on to the next chunk, keeping memory and prompt sizes small.

    *page_start* and *page_end* are 1-indexed inclusive page numbers.
    """
    doc = fitz.open(str(pdf_path))
    bookmark_index = _build_bookmark_index(doc)
    use_bookmarks = bool(bookmark_index)

    # When starting from a page > 1, pre-seed the active chapter context
    # from bookmarks so callers know the current chapter/section.
    pre_title: Optional[str] = None
    pre_headers: list[str] = []
    if use_bookmarks and page_start > 1:
        pre_title, pre_headers = _active_headings_before(doc, page_start)

    try:
        total = len(doc)
        # Convert 1-indexed inclusive range to 0-indexed.
        first = max(page_start - 1, 0)
        last = min(page_end, total) if page_end is not None else total
        first_chunk = True
        for start in range(first, last, chunk_size):
            end = min(start + chunk_size, last)
            chunk: list[PageData] = []
            for page_number in range(start, end):
                page = doc[page_number]
                page_num = page_number + 1

                if use_bookmarks:
                    titles, headers, headings = _headings_for_page(bookmark_index, page_num)
                else:
                    titles, headers = _classify_text_blocks(page)
                    headings = (
                        [HeadingEntry(t, 1) for t in titles]
                        + [HeadingEntry(h, 2) for h in headers]
                    )
                highlights = _extract_highlights(page, page_num)
                chunk.append(
                    PageData(
                        page=page_num,
                        titles=titles,
                        headers=headers,
                        headings=headings,
                        highlights=highlights,
                    )
                )

            # Inject pre-seeded chapter context into the first chunk's first page.
            if first_chunk and (pre_title or pre_headers):
                first_page = chunk[0]
                if pre_title:
                    first_page.titles = [pre_title] + first_page.titles
                first_page.headers = pre_headers + first_page.headers
                pre_title = None
                pre_headers = []
                first_chunk = False

            yield chunk
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# Full-text extraction (for AI-based highlighting)
# ---------------------------------------------------------------------------


def extract_page_text(page: fitz.Page) -> str:
    """Return the full plain text of a page, preserving reading order.

    Applies basic cleanup: removes page footers/numbers and fixes
    broken hyphens from line wrapping.
    """
    import re
    text = page.get_text("text").strip()
    if not text:
        return text

    # Fix soft-hyphenated words split across lines (e.g. "practi‐\nces").
    text = re.sub(r'[\u00ad\u2010\u2011\u2012]\s*\n', '', text)
    text = re.sub(r'(?<=\w)-\n(?=\w)', '', text)

    # Join soft line breaks from PDF layout wrapping — these are mid-sentence
    # line breaks that should be spaces.
    text = re.sub(r'(?<=[a-z,;])\n(?=[a-z])', ' ', text)        # lowercase → lowercase
    text = re.sub(r'(?<=[a-z,;])\n(?=[A-Z])', ' ', text)        # lowercase → uppercase (sentence continues)
    text = re.sub(r'(?<=[\w"])\n(?=[\w"(])', ' ', text)          # word/quote → word/quote

    # Remove common page footer patterns:
    #   "4 \n| \nChapter 1: What Is Systems Thinking?"
    #   "Linear Thinking Is the Default \n| \n5"
    text = re.sub(r'\n\d+\s*\n?\|\s*\n?.*$', '', text)          # "4 | Chapter..."
    text = re.sub(r'\n.*?\s*\n?\|\s*\n?\d+\s*$', '', text)      # "Section | 5"
    text = re.sub(r'\n\d{1,3}\s*$', '', text)                    # trailing page number

    # Remove figure/table captions.
    text = re.sub(r'^Figure \d+[-–]\d+\..*$', '', text, flags=re.MULTILINE)
    text = re.sub(r'^Table \d+[-–]\d+\..*$', '', text, flags=re.MULTILINE)

    # Clean up bracket quote artifacts like "[B]lack-and-white" → "Black-and-white".
    text = re.sub(r'\[([A-Z])\]', r'\1', text)

    # Collapse multiple blank lines left after removals.
    text = re.sub(r'\n{3,}', '\n\n', text)

    return text.strip()


def _join_cross_page_text(pages: list[PageText]) -> list[PageText]:
    """Join text that is split across page boundaries.

    When a page ends mid-sentence (no sentence-ending punctuation) and the
    next page starts with a lowercase letter or continuation, merge the
    trailing fragment with the start of the next page.
    """
    import re
    if len(pages) < 2:
        return pages

    for i in range(len(pages) - 1):
        curr = pages[i]
        nxt = pages[i + 1]
        if not curr.text or not nxt.text:
            continue

        # Check if current page ends mid-sentence.
        curr_stripped = curr.text.rstrip()
        if not curr_stripped:
            continue

        last_char = curr_stripped[-1]
        # Sentence-ending punctuation means the page ends cleanly.
        if last_char in '.!?"\u201d\u2019)':
            continue

        # Check if next page starts with lowercase (continuation).
        nxt_stripped = nxt.text.lstrip()
        if not nxt_stripped:
            continue

        first_char = nxt_stripped[0]
        if first_char.islower() or last_char == ',':
            # Find the end of the continued sentence on the next page.
            # Look for the first sentence-ending punctuation.
            match = re.search(r'[.!?](?:\s|$)', nxt_stripped)
            if match:
                split_pos = match.end()
                fragment = nxt_stripped[:split_pos].strip()
                remainder = nxt_stripped[split_pos:].strip()

                # Append fragment to current page with a space.
                curr.text = curr_stripped + " " + fragment
                nxt.text = remainder
            else:
                # No sentence end found — merge entire next page text
                # into current (rare case).
                curr.text = curr_stripped + " " + nxt_stripped
                nxt.text = ""

    return pages


def extract_pages_text_chunked(
    pdf_path: Path,
    chunk_size: int = 10,
    page_start: int = 1,
    page_end: Optional[int] = None,
) -> Iterator[list[PageText]]:
    """Yield chunks of :class:`PageText` from *pdf_path*.

    Each yielded list contains up to *chunk_size* pages with their full text
    and heading context.  Designed for the ``ai-highlight`` command where AI
    selects key passages from raw page text.

    *page_start* and *page_end* are 1-indexed inclusive page numbers.
    """
    doc = fitz.open(str(pdf_path))
    bookmark_index = _build_bookmark_index(doc)
    use_bookmarks = bool(bookmark_index)

    # Pre-seed chapter context when starting from a page > 1.
    pre_headings: list[HeadingEntry] = []
    if use_bookmarks and page_start > 1:
        pre_title, pre_headers = _active_headings_before(doc, page_start)
        if pre_title:
            pre_headings.append(HeadingEntry(text=pre_title, level=2, y_pos=0.0, source_page=0))
        for h in pre_headers:
            pre_headings.append(HeadingEntry(text=h, level=3, y_pos=0.0, source_page=0))

    try:
        total = len(doc)
        first = max(page_start - 1, 0)
        last = min(page_end, total) if page_end is not None else total
        first_chunk = True

        for start in range(first, last, chunk_size):
            end = min(start + chunk_size, last)
            chunk: list[PageText] = []

            for page_number in range(start, end):
                page = doc[page_number]
                page_num = page_number + 1

                if use_bookmarks:
                    _, _, headings = _headings_for_page(bookmark_index, page_num)
                else:
                    titles, headers = _classify_text_blocks(page)
                    headings = (
                        [HeadingEntry(t, 1) for t in titles]
                        + [HeadingEntry(h, 2) for h in headers]
                    )

                text = extract_page_text(page)
                chunk.append(PageText(page=page_num, headings=headings, text=text))

            # Inject pre-seeded context into the first chunk.
            if first_chunk and pre_headings:
                chunk[0].headings = pre_headings + chunk[0].headings
                pre_headings = []
                first_chunk = False

            # Join sentences split across page boundaries.
            chunk = _join_cross_page_text(chunk)

            yield chunk
    finally:
        doc.close()
