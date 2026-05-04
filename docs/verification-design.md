# Output Verification — Design Document

## 1. Overview

A post-conversion verification module that re-processes the source PDF and compares extracted data against the generated Markdown output. The goal is to detect missing highlights, misattributed headings, ordering errors, and structural issues — giving users confidence that the output faithfully represents their annotations.

## 2. Goals

- Verify that **every highlight** in the source PDF appears in the output Markdown.
- Verify that **headings** in the output correspond to real PDF headings (bookmarks or font-classified).
- Verify that **reading order** (y-position interleaving) is preserved.
- Verify that **cross-page merges** are correct: merged text appears once, not duplicated.
- Detect **structural issues**: empty sections, orphaned formatting artifacts, broken Unicode.
- Provide a **CLI interface** for standalone verification and a `--verify` flag for inline use.
- Return a machine-readable report and a human-readable summary.
- Exit with code 0 (pass) or 1 (discrepancies found) for CI integration.

## 3. Non-Goals

- Validating AI-reformatted content for semantic accuracy (would require a second AI call).
- OCR accuracy checking for scanned PDFs.
- Image or figure extraction validation.
- Performance benchmarking of the conversion pipeline.

## 4. High-Level Architecture

```
┌──────────────┐     ┌──────────────┐     ┌──────────────────┐     ┌──────────────┐
│  Source PDF   │────▶│  PDF         │────▶│  Verification    │────▶│  Report      │
│              │     │  Re-extract  │     │  Engine          │     │  (stdout +   │
│              │     │              │     │  (5 checks)      │     │   JSON)      │
└──────────────┘     └──────────────┘     └──────────────────┘     └──────────────┘
                                                  ▲
┌──────────────┐     ┌──────────────┐             │
│  Output .md  │────▶│  Markdown    │─────────────┘
│              │     │  Parser      │
└──────────────┘     └──────────────┘
```

The verification engine receives two structured inputs — re-extracted PDF data and parsed Markdown data — and runs five independent checks, each producing a list of findings.

## 5. Verification Checks

### 5.1 Highlight Completeness

**Purpose:** Ensure no highlights were lost during conversion.

**Method:**

1. Re-extract all highlight annotations from the source PDF via `process_pdf()`.
2. Parse the output Markdown to collect all non-heading text blocks.
3. For each extracted highlight, fuzzy-match against Markdown text blocks using `difflib.SequenceMatcher` with a similarity threshold of **0.75**.
4. Highlights with no match above the threshold are reported as **missing**.
5. Markdown blocks with no matching highlight are reported as **untraced** (informational, not failures — AI formatting may have split or restructured text).

**Why fuzzy matching?** The pipeline applies several transformations between extraction and output:
- Hyphenated line joins (`re.sub` in `markdown_writer.py`)
- Soft line-break joins (lowercase/uppercase continuation)
- AI reformatting (rewording, bullet restructuring)

Exact matching would produce false positives. A 0.75 threshold accommodates typical transformations while still catching genuinely missing content.

**Output:**
```
Highlight Completeness: 42/45 matched
  MISSING (page 23): "Systems thinking requires us to consider..."
  MISSING (page 37): "The feedback loop between cause and..."
  MISSING (page 37): "Delays in feedback are common in..."
```

### 5.2 Heading Accuracy

**Purpose:** Ensure Markdown headings correspond to real PDF headings.

**Method:**

1. Re-extract headings from the PDF (bookmarks or font-size fallback).
2. Parse `###` and `####` lines from the Markdown.
3. For each Markdown heading, check whether a matching PDF heading exists (exact match after stripping whitespace).
4. Report **phantom headings** (in Markdown but not in PDF) and **dropped headings** (in PDF, present on pages with highlights, but absent from Markdown).

**Note:** Not every PDF heading needs to appear in the output. Headings on pages with no highlights are intentionally skipped. The check only flags headings that *should* be present based on the pages that contributed highlights.

**Output:**
```
Heading Accuracy: 18/18 verified
  All headings trace back to PDF bookmarks/structure.
```

### 5.3 Reading Order

**Purpose:** Verify that headings and highlights on each page appear in the correct top-to-bottom order.

**Method:**

1. For each page in the re-extracted data, build the expected order: sort all headings and highlights by y-position (`y0`).
2. Parse the corresponding section of the Markdown output.
3. Compare the sequence of items. If the Markdown order differs from the y-position order, report the inversion.

**Limitation:** After AI formatting, text may be restructured (e.g., bullets grouped). This check operates on the *raw* Markdown before AI formatting when possible. When verifying AI-formatted output, order checks are relaxed to heading-level only (i.e., verify headings appear before their child highlights, but don't enforce strict highlight-to-highlight order within a section).

**Output:**
```
Reading Order: OK (all pages in correct order)
```

### 5.4 Cross-Page Merge Integrity

**Purpose:** Verify that cross-page merged highlights appear exactly once in the output.

**Method:**

1. Re-run `merge_cross_page_highlights()` on the re-extracted page data.
2. For each merged highlight, search the Markdown output for the merged text (fuzzy match).
3. Also search for the individual *fragments* (pre-merge text from each page).
4. Report issues:
   - **Missing merge**: merged text not found in output.
   - **Duplicate fragments**: both pre-merge fragments appear separately (merge was not applied).
   - **Ghost fragment**: a pre-merge fragment appears alongside the merged version (duplication).

**Output:**
```
Cross-Page Merges: 2/2 correct
```

### 5.5 Structural Validity

**Purpose:** Catch malformed Markdown and extraction artifacts.

**Checks:**

| Check | Description | Severity |
|-------|-------------|----------|
| Empty sections | A heading (`###`/`####`) followed immediately by another heading with no content between them | Warning |
| Orphaned hyphens | Lines consisting of only `-` or `--` (hyphenation artifacts) | Warning |
| Broken Unicode | Null bytes (`\x00`), replacement characters (`\uFFFD`), or isolated combining marks | Error |
| Unclosed formatting | Unmatched `**`, `*`, `` ` `` markers (odd count within a paragraph) | Warning |
| Excessive blank lines | More than 2 consecutive blank lines | Info |

**Output:**
```
Structural Validity: 1 warning
  WARNING (line 84): Empty section — "#### Feedback Loops" followed by "#### Delays"
```

## 6. Markdown Parser

A lightweight regex-based parser that extracts structured data from the output `.md` file. This is *not* a general-purpose Markdown parser — it only needs to recognise the patterns produced by this tool's `markdown_writer.py`.

### Recognised Patterns

| Pattern | Regex | Extracted As |
|---------|-------|-------------|
| Title heading | `^### (.+)$` | `HeadingMatch(level=1, text=...)` |
| Section heading | `^#### (.+)$` | `HeadingMatch(level=2, text=...)` |
| Text block | Non-empty, non-heading lines | `TextBlock(text=..., line_number=...)` |
| AI disclaimer | `<!-- .* -->` | Skipped (not verified) |

### Data Model

```python
@dataclasses.dataclass
class HeadingMatch:
    text: str
    level: int          # 1 = title (###), 2 = section (####)
    line_number: int

@dataclasses.dataclass
class TextBlock:
    text: str
    line_number: int

@dataclasses.dataclass
class ParsedMarkdown:
    headings: list[HeadingMatch]
    text_blocks: list[TextBlock]
```

## 7. Verification Report

### Data Model

```python
@dataclasses.dataclass
class Finding:
    check: str          # e.g. "highlight_completeness"
    severity: str       # "error", "warning", "info"
    message: str
    page: int | None    # source PDF page (if applicable)
    line: int | None    # output Markdown line (if applicable)

@dataclasses.dataclass
class VerificationReport:
    pdf_path: str
    markdown_path: str
    timestamp: str              # ISO 8601
    total_highlights: int       # extracted from PDF
    matched_highlights: int     # found in Markdown
    total_headings: int         # extracted from PDF (on highlighted pages)
    matched_headings: int       # found in Markdown
    total_merges: int           # cross-page merges detected
    correct_merges: int         # merges verified in output
    findings: list[Finding]

    @property
    def passed(self) -> bool:
        return not any(f.severity == "error" for f in self.findings)
```

### Output Formats

**Human-readable summary** (stdout):
```
Verification Report
═══════════════════
PDF:      book.pdf
Markdown: output/book_notes.md
Date:     2026-04-15T12:00:00Z

Highlights:  42/45 matched (3 missing — ERROR)
Headings:    18/18 verified
Order:       OK
Merges:      2/2 correct
Structure:   1 warning

Findings:
  ERROR   [page 23] Missing highlight: "Systems thinking requires us to consider..."
  ERROR   [page 37] Missing highlight: "The feedback loop between cause and..."
  ERROR   [page 37] Missing highlight: "Delays in feedback are common in..."
  WARNING [line 84] Empty section: "#### Feedback Loops" followed by "#### Delays"

Result: FAIL (3 errors, 1 warning)
```

**Machine-readable** (JSON, written to `audit/`):
The report is serialised to JSON and appended to the audit trail as `audit/YYYYMMDD_HHmmss_verify_<filename>.json`.

## 8. CLI Interface

### Standalone Verification

```bash
uv run python -m src.verify_output --pdf book.pdf --markdown output/book_notes.md
```

| Flag | Default | Description |
|------|---------|-------------|
| `--pdf` | *(required)* | Path to the source PDF |
| `--markdown` | *(required)* | Path to the output Markdown file |
| `--threshold` | `0.75` | Fuzzy match similarity threshold (0.0–1.0) |
| `--json` | `false` | Output report as JSON instead of human-readable |
| `--strict` | `false` | Treat warnings as errors (exit 1 on any warning) |

### Inline Verification (post-conversion)

```bash
uv run python -m src.main --input book.pdf --verify
```

When `--verify` is passed, the main CLI runs the full verification after conversion and prints the report. The exit code reflects the verification result.

## 9. File Structure

```
src/
├── verify_output.py       # Verification engine + Markdown parser + CLI
tests/
├── test_verify_output.py  # Unit tests for all 5 checks + parser
docs/
├── verification-design.md # This document
```

A single module `verify_output.py` contains the parser, all five checks, the report builder, and the CLI entry point. This keeps verification self-contained and avoids scattering logic across multiple files for what is a single-concern feature.

## 10. Dependencies

No new dependencies required. The verification module uses only:

- `difflib` (stdlib) — fuzzy string matching via `SequenceMatcher`
- `re` (stdlib) — Markdown parsing patterns
- `dataclasses` (stdlib) — report data model
- `json` (stdlib) — JSON report serialisation
- `click` — CLI (already a project dependency)
- `src.pdf_processor` — re-extract PDF data
- `src.cross_page_merger` — re-run merge detection

## 11. Testing Strategy

Tests use synthetic fixtures (programmatically created PDFs via PyMuPDF and corresponding Markdown strings) to avoid depending on real PDF files in the repository.

| Test | What it validates |
|------|-------------------|
| `test_all_highlights_present` | 100% match → report passes |
| `test_missing_highlights_detected` | Markdown missing a highlight → finding with severity "error" |
| `test_fuzzy_match_handles_reformatting` | Cleaned/reformatted highlight still matches above threshold |
| `test_phantom_heading_detected` | Heading in Markdown not in PDF → finding |
| `test_dropped_heading_detected` | PDF heading on highlighted page missing from Markdown → finding |
| `test_reading_order_preserved` | Correct y-order → no finding |
| `test_reading_order_inversion` | Swapped items → finding |
| `test_merge_correct` | Merged text appears once → passes |
| `test_merge_duplicated` | Both fragments appear separately → finding |
| `test_empty_section_warning` | Consecutive headings → warning |
| `test_broken_unicode_error` | Null bytes in output → error |
| `test_report_passed_property` | No errors → `passed` is True; any error → False |
| `test_json_serialisation` | Report round-trips through JSON |
| `test_markdown_parser` | Parser correctly extracts headings and text blocks |

## 12. Open Questions

- Should the verification report be appended to `audit/log.json` as a new entry type, or stored as a separate JSON file in `audit/`?
- Should `--verify` be the default behaviour after conversion, or always opt-in?
- Should the fuzzy match threshold be configurable per-run, or fixed at 0.75?
- For AI-formatted output, should we verify against the raw Markdown (pre-AI) as well? This would require persisting the intermediate raw Markdown, which is not currently done.
