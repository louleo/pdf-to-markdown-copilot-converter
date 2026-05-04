"""Markdown output generator.

Converts the structured intermediate representation produced by the PDF
processor (and cross-page merger) into a well-formatted Markdown file.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from src.cross_page_merger import MergedHighlight
from src.pdf_processor import HeadingEntry, PageData

# Maximum character length for a heading.  Anything longer is body text
# that happened to use a larger font size — not a real heading.
_MAX_HEADING_LEN = 80


def _is_heading(text: str) -> bool:
    """Return True if *text* looks like a real heading (short, single-line).

    Filters out body-text paragraphs that happen to use a large font.
    """
    if len(text) > _MAX_HEADING_LEN:
        return False
    if "\n" in text:
        return False
    # Sentences ending with a period or ellipsis are usually body text, not
    # headings.  Question marks and exclamation marks are common in real
    # headings (e.g. "What Is Systems Thinking?").
    stripped = text.rstrip()
    if stripped and stripped[-1] in ".…":
        return False
    return True


_SENTENCE_SPLIT_RE = re.compile(r'(?<=[.!?])\s+')


def _trim_overflow_sentences(text: str) -> str:
    """Trim partial sentences at highlight edges from adjacent-text overflow.

    When PDF highlight extraction captures text beyond the annotation
    boundaries, the result often includes:
    - A leading sentence fragment (starts lowercase — tail of previous sentence)
    - A trailing sentence fragment (no terminal punctuation — head of next sentence)

    Only trims when there are multiple sentence-like parts so that a single
    intentional fragment is never discarded.
    """
    parts = _SENTENCE_SPLIT_RE.split(text.strip())

    if len(parts) <= 1:
        return text  # Single fragment — can't distinguish overflow

    start = 0
    end = len(parts)

    # Trim leading overflow: first part starts with a lowercase letter.
    first_alpha = next((c for c in parts[0] if c.isalpha()), None)
    if first_alpha and first_alpha.islower():
        start += 1

    # Trim trailing overflow: last part lacks sentence-ending punctuation.
    if start < end and not re.search(r'[.!?]["\'\u201d\u2019]?\s*$', parts[end - 1]):
        end -= 1

    if start >= end:
        return text  # Everything would be trimmed — return original

    return ' '.join(parts[start:end])


def _clean_highlight_text(text: str) -> str:
    """Clean up extraction artifacts in highlight text."""
    # Join hyphenated words split across lines.
    text = re.sub(r'[\u00ad\u2010\u2011\u2012]\s*\n', '', text)
    text = re.sub(r'(?<=\w)-\n(?=\w)', '', text)
    text = text.replace("\u2013\n", "").replace("\u2014\n", "\u2014")
    # Join soft line breaks (PDF layout wrapping) into single lines.
    text = re.sub(r'\n(?=[a-z])', ' ', text)  # lowercase continuation
    text = re.sub(r'(?<=[a-zA-Z,;])\n(?=[A-Z])', ' ', text)  # sentence continuation
    # Join remaining line breaks after sentence-ending punctuation.
    text = re.sub(r'(?<=[.!?])\s*\n\s*(?=[A-Za-z])', ' ', text)
    # Trim partial sentences from extraction overflow at highlight edges.
    text = _trim_overflow_sentences(text)
    return text


def build_markdown(
    pages: list[PageData],
    merged_highlights: Optional[list[MergedHighlight]] = None,
    document_title: Optional[str] = None,
) -> str:
    """Build a Markdown document by merge-sorting headings and highlights.

    All bookmarks and highlights across all pages are collected into a single
    list keyed by ``(page_number, y_position)`` and sorted in reading order.
    Headings from pages without highlights are included only when they are the
    most recent chapter/section context for a subsequent highlighted page.
    """
    # ── Step 1: collect ALL headings with (page, y) ──
    all_headings: list[tuple[int, float, HeadingEntry]] = []
    for page in pages:
        for h in page.headings:
            if _is_heading(h.text):
                all_headings.append((page.page, h.y_pos, h))

    # ── Step 2: collect ALL highlights with (page, y) ──
    all_highlights: list[tuple[int, float, str]] = []
    for page in pages:
        for hl in page.highlights:
            y = hl.coordinates.get("y0", 0.0)
            text = _clean_highlight_text(hl.text)
            all_highlights.append((page.page, y, text))

    # ── Step 3: determine which headings to include ──
    # Include a heading if:
    #   a) it's on a page that has highlights, OR
    #   b) it's the most recent chapter/section context before a highlighted page
    highlighted_pages = {p.page for p in pages if p.highlights}

    # Build a "last active heading" tracker: for each heading, decide if it
    # Accumulate ALL headings from non-highlighted pages and emit them
    # when a highlighted page arrives.  Since headings carry their
    # source_page, the final (page, y) sort ensures correct ordering
    # — no need to drop sections on chapter boundaries.
    active_headings: list[tuple[int, float, HeadingEntry]] = []
    pending: list[tuple[int, float, HeadingEntry]] = []

    for page in pages:
        page_hdgs = [
            (h.source_page or page.page, h.y_pos, h)
            for h in page.headings if _is_heading(h.text)
        ]

        if page.page in highlighted_pages:
            # Emit all pending headings.
            active_headings.extend(pending)
            pending = []
            # Then include this page's own headings.
            active_headings.extend(page_hdgs)
        else:
            # Accumulate headings from non-highlighted pages.
            pending.extend(page_hdgs)

    # Emit any remaining pending headings (trailing non-highlighted pages).
    active_headings.extend(pending)

    # ── Step 4: merge headings + highlights, sort by (page, y) ──
    items: list[tuple[int, float, str]] = []

    for page_num, y, h in active_headings:
        prefix = "#" * h.level
        items.append((page_num, y, f"{prefix} {h.text}"))

    for page_num, y, text in all_highlights:
        items.append((page_num, y, text))

    items.sort(key=lambda x: (x[0], x[1]))

    # ── Step 5: render ──
    lines: list[str] = []
    for _, _, text in items:
        lines.append(text)
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_markdown(
    content: str,
    original_filename: str,
    output_dir: Path = Path("output"),
) -> Path:
    """Write *content* to a Markdown file in *output_dir*.

    The file is named ``<original_stem>_notes.md``.

    Returns the path to the written file.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(original_filename).stem
    output_path = output_dir / f"{stem}_notes.md"
    output_path.write_text(content, encoding="utf-8")
    return output_path


def get_output_path(
    original_filename: str,
    output_dir: Path = Path("output"),
    suffix: str = "_notes",
) -> Path:
    """Return the output path for *original_filename* and ensure the dir exists."""
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(original_filename).stem
    return output_dir / f"{stem}{suffix}.md"


def append_markdown(content: str, output_path: Path) -> None:
    """Append *content* to *output_path*."""
    with output_path.open("a", encoding="utf-8") as f:
        f.write(content)


def clean_final_output(output_path: Path) -> None:
    """Post-process the final Markdown file to fix formatting issues.

    - Collapses 3+ consecutive blank lines into 2.
    - Removes AI refusal boilerplate (copyright disclaimers).
    - Strips trailing whitespace from lines.
    - Removes trailing orphan bullet lists (< 3 items with no intro).
    """
    text = output_path.read_text(encoding="utf-8")

    # Collapse excessive blank lines.
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")

    # Remove common AI refusal patterns and fallback markers.
    lines = text.split("\n")
    cleaned: list[str] = []
    for line in lines:
        lower = line.strip().lower()
        if any(phrase in lower for phrase in [
            "i cannot reproduce",
            "i can't reproduce",
            "copyright infringement",
            "instead, i can help",
            "would you like assistance",
            "note: this content",
            "<!-- note: ai formatting was unavailable",
        ]):
            continue
        cleaned.append(line.rstrip())

    # Remove trailing orphan bullet lists — bullet items at the very end
    # of the file that appear cut off (fewer than 3 items with no
    # preceding introductory sentence).
    while cleaned:
        last = cleaned[-1].strip()
        if not last:
            cleaned.pop()
            continue
        if last.startswith("•") or last.startswith("-") or re.match(r'^\d+\.', last):
            # Count consecutive trailing bullets.
            bullet_count = 0
            idx = len(cleaned) - 1
            while idx >= 0 and (cleaned[idx].strip().startswith("•")
                                or cleaned[idx].strip().startswith("-")
                                or re.match(r'^\d+\.', cleaned[idx].strip())
                                or not cleaned[idx].strip()):
                if cleaned[idx].strip():
                    bullet_count += 1
                idx -= 1
            # If fewer than 3 trailing bullets, likely truncated — remove them.
            if bullet_count < 3:
                # Remove from idx+1 to end.
                cleaned = cleaned[:idx + 1]
                continue
        break

    # Remove trailing lines ending with ':' (orphaned list intros).
    while cleaned:
        last = cleaned[-1].strip()
        if not last:
            cleaned.pop()
            continue
        if last.endswith(":"):
            cleaned.pop()
            continue
        break

    # Remove trailing boilerplate headings (About the Author, Colophon, etc.).
    _BOILERPLATE_HEADINGS = {
        "about the author", "about the authors", "colophon", "index",
    }
    while cleaned:
        last = cleaned[-1].strip()
        if not last:
            cleaned.pop()
            continue
        if last.startswith("#"):
            heading_text = last.lstrip("#").strip().lower()
            if heading_text in _BOILERPLATE_HEADINGS:
                cleaned.pop()
                continue
        break

    text = "\n".join(cleaned).strip() + "\n"
    output_path.write_text(text, encoding="utf-8")
