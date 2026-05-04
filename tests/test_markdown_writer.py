"""Tests for src.markdown_writer."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.cross_page_merger import MergedHighlight
from src.markdown_writer import build_markdown, write_markdown
from src.pdf_processor import HeadingEntry, HighlightAnnotation, PageData


def _page(
    page_num: int,
    titles: list[str] | None = None,
    headers: list[str] | None = None,
    highlights: list[str] | None = None,
) -> PageData:
    headings: list[HeadingEntry] = []
    y = 10.0
    for t in (titles or []):
        headings.append(HeadingEntry(text=t, level=2, y_pos=y))
        y += 50.0
    for h in (headers or []):
        headings.append(HeadingEntry(text=h, level=3, y_pos=y))
        y += 50.0

    hl_list = []
    hl_y = y + 50.0
    for t in (highlights or []):
        hl_list.append(HighlightAnnotation(text=t, page=page_num, coordinates={"x0": 0, "y0": hl_y, "x1": 0, "y1": hl_y + 14}))
        hl_y += 50.0

    return PageData(
        page=page_num,
        titles=titles or [],
        headers=headers or [],
        headings=headings,
        highlights=hl_list,
    )


class TestBuildMarkdown:
    def test_basic_structure(self):
        pages = [_page(1, titles=["My Title"], headers=["Section A"], highlights=["Note 1"])]
        md = build_markdown(pages)
        assert "## My Title" in md
        assert "### Section A" in md
        assert "Note 1" in md

    def test_multiple_pages(self):
        pages = [
            _page(1, titles=["Title 1"], highlights=["Note A"]),
            _page(2, titles=["Title 2"], highlights=["Note B"]),
        ]
        md = build_markdown(pages)
        assert "Note A" in md
        assert "Note B" in md

    def test_pages_without_highlights_carry_headings(self):
        pages = [
            _page(1, titles=["Chapter 1"], headers=["Section A"]),
            _page(2, titles=["Title 2"], highlights=["Note B"]),
        ]
        md = build_markdown(pages)
        # Headings are injected into page 2's section.
        assert "## Chapter 1" in md
        assert "### Section A" in md
        # Carried headings appear before the highlight.
        assert md.index("## Chapter 1") < md.index("Note B")


class TestWriteMarkdown:
    def test_writes_file(self, tmp_path: Path):
        content = "# Hello\n\nWorld\n"
        path = write_markdown(content, "doc.pdf", output_dir=tmp_path)
        assert path == tmp_path / "doc_notes.md"
        assert path.read_text() == content

    def test_creates_output_dir(self, tmp_path: Path):
        out_dir = tmp_path / "nested" / "output"
        path = write_markdown("# Test\n", "file.pdf", output_dir=out_dir)
        assert path.exists()
        assert path.parent == out_dir
