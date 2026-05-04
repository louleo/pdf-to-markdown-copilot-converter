"""Regression test: build a test PDF with known content and compare output.

The test PDF covers these scenarios:
1. Bookmarks at multiple levels (L1 Part, L2 Chapter, L3 Section, L4 Subsection)
2. Highlights interleaved with headings on the same page (y-position ordering)
3. A highlight ABOVE a heading on the same page
4. Pages with headings but no highlights (carry-forward)
5. Pages with highlights but no headings
6. Cross-page highlight continuation (text split across page boundary)
7. Multiple highlights on a single page
8. Chapter boundary: headings from Chapter 1 must NOT leak into Chapter 2
"""

from __future__ import annotations

from pathlib import Path

import fitz
import pytest

from src.ai_formatter import fallback_format
from src.cross_page_merger import merge_cross_page_highlights
from src.markdown_writer import _clean_highlight_text, build_markdown
from src.pdf_processor import process_pdf, process_pdf_chunked


def _add_text(page: fitz.Page, x: float, y: float, text: str, fontsize: float = 10) -> fitz.Rect:
    """Insert text and return its approximate rect."""
    rc = page.insert_text((x, y), text, fontsize=fontsize)
    # Approximate bounding box (insert_text returns the y after insertion).
    text_width = len(text) * fontsize * 0.5
    rect = fitz.Rect(x, y - fontsize, x + text_width, y + 2)
    return rect


def _add_highlight(page: fitz.Page, x: float, y: float, text: str, fontsize: float = 10) -> None:
    """Insert text and add a highlight annotation over it."""
    rect = _add_text(page, x, y, text, fontsize)
    page.add_highlight_annot(rect)


def _add_body(page: fitz.Page, x: float, y: float, text: str, fontsize: float = 10, max_width: float = 450) -> float:
    """Insert body text, wrapping lines. Returns the y after last line."""
    import textwrap
    chars_per_line = int(max_width / (fontsize * 0.5))
    lines = textwrap.wrap(text, width=chars_per_line)
    for line in lines:
        page.insert_text((x, y), line, fontsize=fontsize)
        y += fontsize + 4
    return y


def _build_test_pdf(path: Path) -> None:
    """Build a realistic multi-page test PDF with bookmarks and highlights.

    Simulates a real technical book with:
    - Cover page
    - Copyright page
    - Table of Contents
    - Preface with body text
    - Multiple parts, chapters, sections, subsections
    - Pages with only body text (no highlights)
    - Highlights interleaved with headings at various y-positions
    - Cross-page highlight continuation
    - Multiple highlights per page
    - Chapter boundary (headings must not leak across chapters)
    """
    doc = fitz.open()
    toc: list[list] = []
    W, H = 595, 842  # A4

    # ══════════════════════════════════════════════════════════════
    # Page 1: Cover
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 120, 300, "The Zorblatt Guide to Widget Engineering", fontsize=28)
    _add_text(p, 140, 360, "A Completely Fictional Handbook", fontsize=14)
    _add_text(p, 200, 450, "by Professor Quux McTestface", fontsize=12)
    toc.append([1, "Cover", 1])

    # ══════════════════════════════════════════════════════════════
    # Page 2: Copyright
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_body(p, 72, 100, "Copyright 2099 Quux McTestface. This is a fake document created solely for automated testing purposes. Published by Imaginary Books LLC. ISBN: 000-0-000000-00-0.")
    _add_body(p, 72, 200, "No real content exists in this document. All text is fabricated for test purposes only.")
    toc.append([1, "Copyright", 2])

    # ══════════════════════════════════════════════════════════════
    # Page 3: Table of Contents
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 72, 80, "Table of Contents", fontsize=20)
    toc.append([1, "Table of Contents", 3])
    y = 130
    toc_entries = [
        "Preface .................................. 4",
        "Part I. Zorblatt Basics ................. 5",
        "  Chapter 1. Widget Fundamentals ........ 6",
        "  Chapter 2. Sprocket Patterns .......... 11",
        "Part II. Applied Zorblatics ............. 14",
        "  Chapter 3. Gizmo Calibration .......... 15",
    ]
    for entry in toc_entries:
        _add_text(p, 72, y, entry, fontsize=10)
        y += 20

    # ══════════════════════════════════════════════════════════════
    # Page 4: Preface (body text, no highlights)
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 72, 80, "Preface", fontsize=20)
    toc.append([1, "Preface", 4])
    _add_body(p, 72, 130,
        "This fictional handbook explores the entirely made-up discipline of "
        "zorblatt engineering. Every concept, technique, and example in this book "
        "is completely fabricated for the purpose of automated software testing. "
        "Any resemblance to actual engineering practices is purely coincidental "
        "and should be treated as a happy accident.")
    _add_body(p, 72, 260,
        "I wrote this fake book because our test suite needed a realistic PDF "
        "fixture with multiple chapters, sections, highlights, and edge cases. "
        "If you are reading this, something has gone wonderfully right.")

    # ══════════════════════════════════════════════════════════════
    # Page 5: Part I title page (no highlights)
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 150, 400, "Part I. Zorblatt Basics", fontsize=24)
    toc.append([1, "Part I. Zorblatt Basics", 5])

    # ══════════════════════════════════════════════════════════════
    # Page 6: Chapter 1 opener — title + intro body (no highlights)
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 72, 80, "Chapter 1. Widget Fundamentals", fontsize=20)
    toc.append([2, "Chapter 1. Widget Fundamentals", 6])
    _add_body(p, 72, 140,
        "In this chapter we explore the foundational ideas behind widget "
        "construction. These concepts are entirely fictional and will recur "
        "throughout the book as running examples for our test suite.")

    # ══════════════════════════════════════════════════════════════
    # Page 7: Section — heading + body + highlight
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 72, 80, "What Is a Widget?", fontsize=14)
    toc.append([3, "What Is a Widget?", 7])
    _add_body(p, 72, 120,
        "A widget is a fictional component that exists only in this test PDF. "
        "Widgets come in various shapes and sizes, none of which correspond to "
        "anything in the real world.")
    _add_highlight(p, 72, 280,
        "Core concepts are the building blocks of systems thinking.")
    _add_body(p, 72, 320,
        "Understanding widgets requires practice and a willingness to embrace "
        "completely made-up terminology.")

    # ══════════════════════════════════════════════════════════════
    # Page 8: Subsection — highlight ABOVE heading, then heading,
    #         then highlight BELOW heading
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_body(p, 72, 60,
        "Before we examine the next topic, consider how often we take our "
        "assumptions about fictional zorblatt components for granted:")
    _add_highlight(p, 72, 130,
        "This highlight is above the subsection heading.")
    _add_body(p, 72, 170,
        "Now let us formalize some entirely made-up principles.")
    _add_text(p, 72, 220, "Zorblatt Principles", fontsize=14)
    toc.append([4, "Zorblatt Principles", 8])
    _add_body(p, 72, 260,
        "The following principles have been invented specifically to test "
        "our PDF extraction pipeline.")
    _add_highlight(p, 72, 340,
        "Relationships produce effect in every system.")
    _add_body(p, 72, 380,
        "This fake principle challenges us to look beyond individual test "
        "components and consider how they interact.")

    # ══════════════════════════════════════════════════════════════
    # Page 9: Section heading + body, NO highlights (carry-forward test)
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 72, 80, "Modeling Techniques", fontsize=14)
    toc.append([3, "Modeling Techniques", 9])
    _add_body(p, 72, 120,
        "Modeling in zorblatt engineering is the practice of drawing imaginary "
        "diagrams on fictional whiteboards. These models represent nothing real "
        "and exist solely to verify that our carry-forward logic works correctly.")
    _add_body(p, 72, 230,
        "There are many approaches to fake modeling. Some are formally nonsensical, "
        "while others are informally absurd. The best approach depends on which "
        "test case you are trying to exercise.")

    # ══════════════════════════════════════════════════════════════
    # Page 10: Highlight only, no headings (inherits from page 9)
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_body(p, 72, 60,
        "One of the most powerful aspects of fictional modeling is that it forces "
        "your test suite to handle pages without any bookmark headings.")
    _add_highlight(p, 72, 150,
        "Models make thinking visible.")
    _add_body(p, 72, 190,
        "Remember: all test fixtures are wrong, but some are useful. The goal is "
        "not perfection but adequate test coverage.")

    # ══════════════════════════════════════════════════════════════
    # Page 11: Chapter 2 opener (no highlights — chapter boundary test)
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 72, 80, "Chapter 2. Sprocket Patterns", fontsize=20)
    toc.append([2, "Chapter 2. Sprocket Patterns", 11])
    _add_body(p, 72, 140,
        "Sprocket patterns are recurring fictional structures that emerge from "
        "the imaginary relationships among zorblatt components. In this chapter "
        "we learn to recognize made-up patterns in our test data.")

    # ══════════════════════════════════════════════════════════════
    # Page 12: Section + body + highlight
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 72, 80, "Pattern Recognition", fontsize=14)
    toc.append([3, "Pattern Recognition", 12])
    _add_body(p, 72, 120,
        "To see patterns in zorblatt data, you must first slow down and stare "
        "at the fictional output. Pattern recognition in test fixtures is a "
        "skill that improves with deliberate repetition of test runs.")
    _add_highlight(p, 72, 260,
        "Patterns govern where we put new code.")
    _add_body(p, 72, 300,
        "When you can describe a fake pattern, you can begin to write a test "
        "for it. Be careful — changing one test often breaks others.")

    # ══════════════════════════════════════════════════════════════
    # Page 13: Cross-page highlight — first part (near bottom)
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_body(p, 72, 60,
        "The relationship between test structure and test behavior is one of the "
        "most important ideas in zorblatt engineering. Consider the following:")
    _add_highlight(p, 72, 780,
        "Systems thinking requires understanding how parts")

    # ══════════════════════════════════════════════════════════════
    # Page 14: Part II title + cross-page highlight second part (near top)
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_highlight(p, 72, 50,
        "work together to produce emergent behavior.")
    _add_text(p, 150, 400, "Part II. Applied Zorblatics", fontsize=24)
    toc.append([1, "Part II. Applied Zorblatics", 14])

    # ══════════════════════════════════════════════════════════════
    # Page 15: Chapter 3 opener (no highlights)
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 72, 80, "Chapter 3. Gizmo Calibration", fontsize=20)
    toc.append([2, "Chapter 3. Gizmo Calibration", 15])
    _add_body(p, 72, 140,
        "Gizmo calibration is the fictional process by which imaginary devices "
        "are tuned to produce maximum test coverage. Without calibration, gizmos "
        "stagnate and test suites become unreliable.")

    # ══════════════════════════════════════════════════════════════
    # Page 16: Section with subsection (BOTH without highlights)
    #          — extreme carry-forward: 3 consecutive non-highlight pages
    #            (pages 14 Part, 15 Chapter, 16 Section+Subsection)
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 72, 80, "Calibration Theory", fontsize=14)
    toc.append([3, "Calibration Theory", 16])
    _add_body(p, 72, 120,
        "Before we practice calibration, we must understand its theoretical "
        "foundations. This entirely made-up theory has no basis in reality.")
    _add_text(p, 72, 300, "Thermal Zorblatt Equilibrium", fontsize=12)
    toc.append([4, "Thermal Zorblatt Equilibrium", 16])
    _add_body(p, 72, 340,
        "Thermal zorblatt equilibrium is achieved when all fictional gizmos "
        "reach the same imaginary temperature. This has never happened.")

    # ══════════════════════════════════════════════════════════════
    # Page 17: Another section, still no highlights
    #          — tests that MULTIPLE sections carry forward properly
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 72, 80, "Quantum Sprocket Dynamics", fontsize=14)
    toc.append([3, "Quantum Sprocket Dynamics", 17])
    _add_body(p, 72, 120,
        "Quantum sprocket dynamics studies the behavior of fictional sprockets "
        "at impossibly small scales. This field does not exist.")

    # ══════════════════════════════════════════════════════════════
    # Page 18: Section + 3 highlights (multi-highlight page)
    #          — ALL headings from pages 15-17 should appear before these
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 72, 80, "Calibration Loops", fontsize=14)
    toc.append([3, "Calibration Loops", 18])
    _add_body(p, 72, 120,
        "A calibration loop is a fictional cycle where the output of one test "
        "becomes the input for the next. Here are three fake principles:")
    _add_highlight(p, 72, 220,
        "Ask for the feedback you need.")
    _add_body(p, 72, 260,
        "Do not wait for the zorblatt feedback fairy. Proactively seek calibration "
        "data from people who disagree with your fictional measurements.")
    _add_highlight(p, 72, 370,
        "Design feedback loops that include learning.")
    _add_body(p, 72, 410,
        "A calibration loop that does not change gizmo behavior is just noise. "
        "Ensure that the feedback tunes the next iteration.")
    _add_highlight(p, 72, 530,
        "The golden rule: take what you need and leave the rest.")
    _add_body(p, 72, 570,
        "Not all calibration data is equally valuable. Apply fictional judgment "
        "to decide which readings to act on.")

    # ══════════════════════════════════════════════════════════════
    # Page 19: Section + highlight (final page)
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 72, 80, "Designing for Change", fontsize=14)
    toc.append([3, "Designing for Change", 19])
    _add_body(p, 72, 120,
        "The only constant in zorblatt engineering is change. Test fixtures that "
        "cannot adapt to changing requirements become liabilities.")
    _add_highlight(p, 72, 240,
        "Structure produces behavior. Change the structure to change the behavior.")
    _add_body(p, 72, 290,
        "This fictional insight reminds us that blaming individual test "
        "cases for systemic failures is rarely productive.")

    # ══════════════════════════════════════════════════════════════
    # Page 20: Highlights with extraction OVERFLOW
    #          — three highlights on one page, each with a different
    #            overflow pattern (leading, trailing, both).
    # ══════════════════════════════════════════════════════════════
    p = doc.new_page(width=W, height=H)
    _add_text(p, 72, 80, "Overflow Handling", fontsize=14)
    toc.append([3, "Overflow Handling", 20])
    _add_body(p, 72, 120,
        "The following examples demonstrate how extraction can capture "
        "adjacent text when highlight rectangles extend beyond the "
        "highlighted region.")

    # --- Highlight 1: LEADING overflow ---
    # End of a previous sentence (captured as overflow)
    p.insert_text((72, 220), "fictional components in unexpected ways.", fontsize=10)
    # Target highlighted sentence
    p.insert_text((72, 240), "Understanding connections is the first step.", fontsize=10)
    # Highlight rect covers BOTH lines
    rect = fitz.Rect(72, 208, 450, 252)
    p.add_highlight_annot(rect)

    # --- Highlight 2: TRAILING overflow ---
    # Target highlighted sentence
    p.insert_text((72, 340), "Every system has emergent properties.", fontsize=10)
    # Start of the next sentence (captured as overflow)
    p.insert_text((72, 360), "These properties arise from the", fontsize=10)
    # Highlight rect covers BOTH lines
    rect = fitz.Rect(72, 328, 400, 372)
    p.add_highlight_annot(rect)

    # --- Highlight 3: BOTH leading AND trailing overflow ---
    # End of a previous sentence (leading overflow)
    p.insert_text((72, 460), "of individual components.", fontsize=10)
    # Target highlighted sentence
    p.insert_text((72, 480), "The whole is greater than the sum of its parts.", fontsize=10)
    # Start of a following sentence (trailing overflow)
    p.insert_text((72, 500), "When we examine", fontsize=10)
    # Highlight rect covers ALL three lines
    rect = fitz.Rect(72, 448, 450, 512)
    p.add_highlight_annot(rect)

    doc.set_toc(toc)
    doc.save(str(path))
    doc.close()


# Expected raw markdown output (without AI formatting).
# This is what build_markdown should produce after extraction + merge.
EXPECTED_HEADINGS_AND_ORDER = [
    # Pages 5-6: Part I + Chapter 1 (no highlights, carried forward to page 7)
    ("# Part I. Zorblatt Basics", True),
    ("## Chapter 1. Widget Fundamentals", True),
    # Page 7: section heading then highlight
    ("### What Is a Widget?", True),
    ("Core concepts are the building blocks of systems thinking.", False),
    # Page 8: highlight above subsection, then heading, then highlight below
    ("This highlight is above the subsection heading.", False),
    ("#### Zorblatt Principles", True),
    ("Relationships produce effect in every system.", False),
    # Pages 9-10: "Modeling Techniques" carried forward, then highlight on page 10
    ("### Modeling Techniques", True),
    ("Models make thinking visible.", False),
    # Pages 11-12: Chapter 2 (no Chapter 1 headings leaking!)
    ("## Chapter 2. Sprocket Patterns", True),
    ("### Pattern Recognition", True),
    ("Patterns govern where we put new code.", False),
    # Pages 13-14: cross-page merged highlight
    ("Systems thinking requires understanding how parts work together to produce emergent behavior.", False),
    # Pages 15-17: THREE consecutive non-highlight pages — ALL headings must appear
    ("# Part II. Applied Zorblatics", True),
    ("## Chapter 3. Gizmo Calibration", True),
    ("### Calibration Theory", True),
    ("#### Thermal Zorblatt Equilibrium", True),
    ("### Quantum Sprocket Dynamics", True),
    # Page 18: section heading + 3 highlights in order
    ("### Calibration Loops", True),
    ("Ask for the feedback you need.", False),
    ("Design feedback loops that include learning.", False),
    ("The golden rule: take what you need and leave the rest.", False),
    # Page 19: final section
    ("### Designing for Change", True),
    ("Structure produces behavior. Change the structure to change the behavior.", False),
    # Page 20: highlights with overflow — fragments trimmed
    ("### Overflow Handling", True),
    ("Understanding connections is the first step.", False),
    ("Every system has emergent properties.", False),
    ("The whole is greater than the sum of its parts.", False),
]


FIXTURE_PDF = Path(__file__).parent / "fixtures" / "regression_test.pdf"


@pytest.fixture()
def test_pdf() -> Path:
    assert FIXTURE_PDF.exists(), (
        f"Fixture PDF not found at {FIXTURE_PDF}. "
        f"Regenerate with: uv run python -c "
        f"\"from tests.test_regression import _build_test_pdf; "
        f"_build_test_pdf(Path('tests/fixtures/regression_test.pdf'))\""
    )
    return FIXTURE_PDF


class TestRegressionFullPipeline:
    """End-to-end regression test comparing output against expected content."""

    def test_extraction_ordering(self, test_pdf: Path):
        """Verify headings and highlights appear in correct reading order."""
        pages = process_pdf(test_pdf)
        pages, merged = merge_cross_page_highlights(pages)
        md = build_markdown(pages, merged)

        # Extract all non-empty content lines (skip blank lines).
        lines = [line.strip() for line in md.split("\n") if line.strip()]

        for expected_text, is_heading in EXPECTED_HEADINGS_AND_ORDER:
            assert expected_text in md, (
                f"Expected text not found in output: {expected_text!r}"
            )

        # Verify ordering: each expected item appears after the previous one.
        last_pos = -1
        for expected_text, _ in EXPECTED_HEADINGS_AND_ORDER:
            pos = md.index(expected_text)
            assert pos > last_pos, (
                f"Ordering violation: {expected_text!r} at pos {pos} "
                f"should be after pos {last_pos}"
            )
            last_pos = pos

    def test_chapter_boundary_no_leak(self, test_pdf: Path):
        """Headings from Chapter 1 must not appear after Chapter 2."""
        pages = process_pdf(test_pdf)
        pages, merged = merge_cross_page_highlights(pages)
        md = build_markdown(pages, merged)

        ch2_pos = md.index("## Chapter 2. Sprocket Patterns")
        # "What Is a Widget?" and "Zorblatt Principles" belong to Ch1
        for ch1_heading in ["What Is a Widget?", "Zorblatt Principles"]:
            if ch1_heading in md:
                assert md.index(ch1_heading) < ch2_pos, (
                    f"Chapter 1 heading {ch1_heading!r} leaked after Chapter 2"
                )

    def test_all_headings_from_non_highlight_pages(self, test_pdf: Path):
        """ALL headings from non-highlight pages must appear in the output."""
        pages = process_pdf(test_pdf)
        pages, merged = merge_cross_page_highlights(pages)
        md = build_markdown(pages, merged)

        # These headings are on pages without highlights but should still appear
        non_hl_headings = [
            "# Part I. Zorblatt Basics",              # page 5 (no highlights)
            "## Chapter 1. Widget Fundamentals",       # page 6 (no highlights)
            "### Modeling Techniques",                  # page 9 (no highlights)
            "## Chapter 2. Sprocket Patterns",          # page 11 (no highlights)
            "# Part II. Applied Zorblatics",            # page 14 (no highlights)
            "## Chapter 3. Gizmo Calibration",          # page 15 (no highlights)
            "### Calibration Theory",                   # page 16 (no highlights)
            "#### Thermal Zorblatt Equilibrium",        # page 16 (no highlights)
            "### Quantum Sprocket Dynamics",             # page 17 (no highlights)
        ]
        for heading in non_hl_headings:
            assert heading in md, (
                f"Heading from non-highlight page missing: {heading!r}"
            )

    def test_highlight_above_heading_on_same_page(self, test_pdf: Path):
        """A highlight above a heading on the same page should appear first."""
        pages = process_pdf(test_pdf)
        pages, merged = merge_cross_page_highlights(pages)
        md = build_markdown(pages, merged)

        hl_pos = md.index("This highlight is above the subsection heading.")
        heading_pos = md.index("#### Zorblatt Principles")
        assert hl_pos < heading_pos, (
            "Highlight above heading should appear before the heading"
        )

    def test_cross_page_merge(self, test_pdf: Path):
        """Highlights split across pages should be merged into one."""
        pages = process_pdf(test_pdf)
        pages, merged = merge_cross_page_highlights(pages)
        md = build_markdown(pages, merged)

        merged_text = "Systems thinking requires understanding how parts work together to produce emergent behavior."
        assert merged_text in md, "Cross-page highlight not merged"

        # The partial texts should NOT appear separately.
        assert "Systems thinking requires understanding how parts\n" not in md

    def test_no_blockquotes_no_page_numbers(self, test_pdf: Path):
        """Output should not contain > blockquotes or ## Page N."""
        pages = process_pdf(test_pdf)
        pages, merged = merge_cross_page_highlights(pages)
        md = build_markdown(pages, merged)

        for line in md.split("\n"):
            stripped = line.strip()
            if stripped:
                assert not stripped.startswith("> "), (
                    f"Unexpected blockquote: {stripped!r}"
                )
                assert not stripped.startswith("## Page "), (
                    f"Unexpected page number: {stripped!r}"
                )

    def test_multiple_highlights_preserve_order(self, test_pdf: Path):
        """Multiple highlights on one page should be in y-position order."""
        pages = process_pdf(test_pdf)
        pages, merged = merge_cross_page_highlights(pages)
        md = build_markdown(pages, merged)

        h1 = md.index("Ask for the feedback you need.")
        h2 = md.index("Design feedback loops that include learning.")
        h3 = md.index("The golden rule: take what you need and leave the rest.")
        assert h1 < h2 < h3

    def test_chunked_matches_full(self, test_pdf: Path):
        """Chunked processing should produce the same content as full processing."""
        # Full
        pages_full = process_pdf(test_pdf)
        pages_full, merged_full = merge_cross_page_highlights(pages_full)
        md_full = build_markdown(pages_full, merged_full)

        # Chunked (small chunks to exercise chunk boundaries)
        chunks_md = []
        for chunk in process_pdf_chunked(test_pdf, chunk_size=3):
            chunk_pages, chunk_merged = merge_cross_page_highlights(chunk)
            chunk_md = build_markdown(chunk_pages, chunk_merged)
            if chunk_md.strip():
                chunks_md.append(chunk_md.strip())
        md_chunked = "\n\n".join(chunks_md)

        # Both should contain the same highlights (order may differ
        # at chunk boundaries, so check content presence).
        for expected_text, _ in EXPECTED_HEADINGS_AND_ORDER:
            if not expected_text.startswith("#"):
                assert expected_text in md_chunked, (
                    f"Chunked output missing: {expected_text!r}"
                )


class TestPartialSentenceCleanup:
    """Unit tests for _clean_highlight_text handling of overflow from adjacent sentences.

    When PDF highlight extraction captures text beyond the annotation
    boundaries, the result often includes leading/trailing sentence fragments.
    These tests verify that such fragments are trimmed.
    """

    def test_leading_partial_sentence_trimmed(self):
        """Leading lowercase fragment (end of previous sentence) should be trimmed."""
        text = "produce unexpected outcomes. Understanding connections is the first step."
        result = _clean_highlight_text(text)
        assert result == "Understanding connections is the first step."

    def test_trailing_partial_sentence_trimmed(self):
        """Trailing fragment without sentence-ending punctuation should be trimmed."""
        text = "Every system has emergent properties. These properties arise from the"
        result = _clean_highlight_text(text)
        assert result == "Every system has emergent properties."

    def test_both_leading_and_trailing_trimmed(self):
        """Both leading and trailing overflow should be trimmed."""
        text = "of individual components. The whole is greater than the sum of its parts. When we examine"
        result = _clean_highlight_text(text)
        assert result == "The whole is greater than the sum of its parts."

    def test_complete_sentences_unchanged(self):
        """Two complete sentences should not be trimmed."""
        text = "Systems thinking is nonlinear. It requires practice."
        result = _clean_highlight_text(text)
        assert result == text

    def test_single_sentence_with_period_unchanged(self):
        """A single complete sentence should not be trimmed."""
        text = "Core concepts are the building blocks."
        result = _clean_highlight_text(text)
        assert result == "Core concepts are the building blocks."

    def test_single_fragment_without_period_unchanged(self):
        """A single fragment without period should not be trimmed (might be intentional)."""
        text = "understanding how parts work together"
        result = _clean_highlight_text(text)
        assert result == "understanding how parts work together"

    def test_question_mark_preserved(self):
        """Sentences ending with ? should be preserved; leading overflow trimmed."""
        text = "some earlier context. Why does systems thinking matter?"
        result = _clean_highlight_text(text)
        assert result == "Why does systems thinking matter?"

    def test_exclamation_mark_preserved(self):
        """Sentences ending with ! should be preserved."""
        text = "component. This is important! But we also need to"
        result = _clean_highlight_text(text)
        assert result == "This is important!"

    def test_multiline_overflow_joined_and_trimmed(self):
        """Multi-line text with overflow should be joined and trimmed."""
        text = "unexpected ways.\nUnderstanding connections is the first step.\nThis requires"
        result = _clean_highlight_text(text)
        assert result == "Understanding connections is the first step."

    def test_multiple_complete_sentences_preserved(self):
        """Multiple complete sentences should all be preserved."""
        text = "Structure produces behavior. Change the structure to change the behavior."
        result = _clean_highlight_text(text)
        assert result == text

    def test_bullet_list_preserved(self):
        """Bullet-point lists should not be disrupted by overflow trimming."""
        text = "How do the parts interdepend?\n• How do they share information?"
        result = _clean_highlight_text(text)
        # Should preserve the bullet content (both are questions, no overflow)
        assert "How do the parts interdepend?" in result
        assert "How do they share information?" in result


class TestOverflowFullPipeline:
    """Full pipeline tests for highlights with extraction overflow."""

    def test_leading_overflow_trimmed(self, test_pdf: Path):
        """Leading overflow from previous sentence should be trimmed in output."""
        pages = process_pdf(test_pdf)
        pages, merged = merge_cross_page_highlights(pages)
        md = build_markdown(pages, merged)

        assert "Understanding connections is the first step." in md
        # The leading fragment should NOT appear as part of the highlight
        assert "fictional components in unexpected ways. Understanding" not in md

    def test_trailing_overflow_trimmed(self, test_pdf: Path):
        """Trailing overflow into next sentence should be trimmed in output."""
        pages = process_pdf(test_pdf)
        pages, merged = merge_cross_page_highlights(pages)
        md = build_markdown(pages, merged)

        assert "Every system has emergent properties." in md
        # The trailing fragment should NOT appear
        assert "These properties arise from the" not in md

    def test_both_overflow_trimmed(self, test_pdf: Path):
        """Both leading and trailing overflow should be trimmed."""
        pages = process_pdf(test_pdf)
        pages, merged = merge_cross_page_highlights(pages)
        md = build_markdown(pages, merged)

        assert "The whole is greater than the sum of its parts." in md
        assert "of individual components. The whole" not in md
        assert "its parts. When we examine" not in md
