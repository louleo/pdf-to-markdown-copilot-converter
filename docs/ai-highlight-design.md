# AI Highlight Command — Design Document

## 1. Overview

A new CLI command (`ai-highlight`) that extracts **all text** from each PDF page, sends it to an AI provider, and asks the AI to identify the passages worth keeping in the final study notes. Unlike the existing command which relies on user-created PDF highlight annotations, this command uses AI judgment to determine what is noteworthy.

### Current Flow (existing `cli` command)

```
PDF → Extract user highlights → Cross-page merge → Build markdown → AI formats → Output
```

### New Flow (`ai-highlight` command)

```
PDF → Extract full page text + headings → AI selects key passages → Build markdown → Output
```

## 2. Goals

- Allow users to produce study notes from PDFs that have **no highlight annotations**.
- Leverage AI to identify key concepts, definitions, important arguments, and noteworthy passages.
- Reuse the existing AI provider infrastructure (Copilot, ChatGPT, Gemini).
- Maintain the same chunked-processing model to keep prompt sizes manageable.
- Preserve the audit trail requirement.
- Keep the existing command unchanged—this is additive.

## 3. Non-Goals

- Replacing the existing highlight-based command.
- Summarisation or paraphrasing—the AI should select and return **verbatim** passages from the source text, not rewrite them.
- Image or table extraction.

## 4. CLI Interface

```
pdf2md ai-highlight \
  --input <path-or-gdrive-ref> \
  --ai-provider copilot|chatgpt|gemini \
  --output-dir output \
  --chunk-size 10 \
  --pages 1-50 \
  --verbose
```

All options mirror the existing command. `--ai-provider` is **required** (there is no meaningful fallback—AI selection is the core of this feature).

## 5. Architecture

### 5.1 New Components

| Component | File | Purpose |
|---|---|---|
| `extract_page_text()` | `src/pdf_processor.py` | Extract full plain text from a page. |
| `extract_pages_text_chunked()` | `src/pdf_processor.py` | Yield chunks of `(page_num, headings, full_text)`. |
| `HIGHLIGHT_PROMPT` | `src/ai_formatter.py` | New prompt template instructing the AI to select key passages. |
| `ai_highlight` CLI command | `src/main.py` | New Click command wired into the existing CLI group. |

### 5.2 Reused Components

| Component | Reuse |
|---|---|
| AI provider registry + providers | As-is. Same `format_with_ai()` call with a different prompt. |
| Audit logger | As-is. Same `copy_to_audit()` + `log_entry()`. |
| Input source handler | As-is. Same `get_source()`. |
| Markdown writer | `append_markdown()`, `get_output_path()` reused. `build_markdown()` is **not** used (no `PageData` with highlights). |
| Cross-page merger | **Not used**—no highlight annotations to merge. |

### 5.3 Data Flow

```
1. Resolve input, audit copy, log "started"
2. Open PDF, build bookmark index
3. For each chunk of N pages:
   a. Extract full text + headings for each page
   b. Build a combined text block:
        ### Chapter Title
        #### Section
        <full page text for page K>
        <full page text for page K+1>
        ...
   c. Send to AI with HIGHLIGHT_PROMPT → AI returns selected passages with headings
   d. Append AI output to the output file
4. Log "completed"
```

## 6. Detailed Design

### 6.1 Full-Text Extraction (`pdf_processor.py`)

Add a lightweight function to extract all text from a page:

```python
def extract_page_text(page: fitz.Page) -> str:
    """Return the full plain text of a page, preserving reading order."""
    return page.get_text("text").strip()
```

Add a chunked iterator that yields page text with headings:

```python
@dataclasses.dataclass
class PageText:
    """Full text content of a single PDF page with heading context."""
    page: int
    headings: list[HeadingEntry]
    text: str

def extract_pages_text_chunked(
    pdf_path: Path,
    chunk_size: int = 10,
    page_start: int = 1,
    page_end: int | None = None,
) -> Iterator[list[PageText]]:
    """Yield chunks of PageText from the PDF."""
```

This follows the same pattern as `process_pdf_chunked` but captures full text instead of highlights.

### 6.2 AI Highlight Prompt (`ai_formatter.py`)

```python
HIGHLIGHT_PROMPT = (
    "You are a study-notes assistant. The input below contains the full text "
    "of several pages from a book the user owns, with section headings.\n\n"
    "YOUR TASK: Select the passages that a student should keep in their study "
    "notes. Return ONLY the selected passages, preserving the original wording "
    "exactly (verbatim). Do NOT summarise, paraphrase, or add commentary.\n\n"
    "WHAT TO SELECT:\n"
    "- Key definitions and core concepts\n"
    "- Important arguments, theses, and conclusions\n"
    "- Memorable examples that illustrate a concept\n"
    "- Lists of principles, rules, or steps\n"
    "- Anything the author explicitly flags as important\n\n"
    "WHAT TO SKIP:\n"
    "- Filler text, transitions, and repetitive elaboration\n"
    "- Publishing metadata (copyright, ISBN, page numbers)\n"
    "- Table of contents entries\n"
    "- Acknowledgements and dedications (unless substantive)\n\n"
    "FORMAT:\n"
    "- Keep all headings (### and ####) that have selected passages under them.\n"
    "- Drop headings that have no selected passages.\n"
    "- Separate each selected passage with a blank line.\n"
    "- Fix obvious OCR artifacts (broken hyphens, stray whitespace) but do "
    "not change wording.\n\n"
    "---\n{text}\n---"
)
```

### 6.3 CLI Command (`main.py`)

Convert the current single command into a Click **group** with two sub-commands:

```python
@click.group()
def cli():
    """PDF-to-Markdown converter."""

@cli.command()
# ... existing options ...
def highlights(input_ref, ai_provider, ...):
    """Convert highlighted PDF text into Markdown notes."""
    # Current logic moves here.

@cli.command()
@click.option("--input", "input_ref", required=True, ...)
@click.option("--ai-provider", required=True, ...)  # Required for this command
@click.option("--output-dir", default="output", ...)
@click.option("--chunk-size", default=10, ...)
@click.option("--pages", default=None, ...)
@click.option("--verbose", "-v", is_flag=True, ...)
def ai_highlight(input_ref, ai_provider, output_dir, chunk_size, pages, verbose):
    """Use AI to select key passages from PDF pages."""
```

### 6.4 Processing Loop (inside `ai_highlight` command)

```python
for chunk in extract_pages_text_chunked(pdf_path, chunk_size, page_start, page_end):
    # Build combined text with headings
    block_parts = []
    for pt in chunk:
        for h in pt.headings:
            prefix = "#" * h.level
            block_parts.append(f"{prefix} {h.text}")
        block_parts.append(pt.text)
        block_parts.append("")  # blank line between pages

    raw_text = "\n".join(block_parts)

    # Send to AI with highlight prompt
    formatted = format_with_ai(raw_text, provider_name=ai_provider, prompt_template=HIGHLIGHT_PROMPT)

    # Append to output
    append_markdown(formatted + "\n\n", out_path)
```

## 7. Backward Compatibility

- The current single-command CLI becomes a Click group with sub-commands.
- `pdf2md highlights ...` replaces the current `pdf2md ...` (the existing command).
- To avoid breaking existing scripts, make `highlights` the **default command** by using Click's `invoke_without_command` + a redirect, or add a deprecation wrapper.
- Alternative: keep the existing command as-is and register `ai-highlight` as a second entry point. This is simpler—prefer this approach.

**Chosen approach:** Register a second entry point `pdf2md-ai-highlight` in `pyproject.toml`, and add `ai-highlight` as a Click group sub-command. The existing `pdf2md` entry point remains unchanged.

Actually, simplest approach: convert to a Click group with two commands (`highlights` and `ai-highlight`), with `highlights` as the default when invoked without a sub-command. This preserves `pdf2md --input ...` for backward compatibility.

## 8. Testing

### Unit Tests (`tests/test_pdf_processor.py`)

- Test `extract_page_text()` returns non-empty text for a page with content.
- Test `extract_pages_text_chunked()` yields correct chunk sizes and page ranges.
- Test `PageText` dataclass fields.

### Unit Tests (`tests/test_ai_formatter.py`)

- Test that `HIGHLIGHT_PROMPT` template accepts `{text}` substitution.
- Test `format_with_ai()` with the highlight prompt (mock the provider).

### Integration Test

- Test the full `ai-highlight` command with a mock AI provider that returns a fixed string.

## 9. Implementation Plan

1. Add `PageText`, `extract_page_text()`, `extract_pages_text_chunked()` to `pdf_processor.py`.
2. Add `HIGHLIGHT_PROMPT` to `ai_formatter.py`.
3. Refactor `main.py`: convert to Click group, move existing logic to `highlights` command, add `ai_highlight` command.
4. Add tests.
5. Update `README.md` with new command documentation.

## 10. Open Questions

1. **Chunk size tuning** — Full page text is much larger than highlights alone. Should the default `--chunk-size` be smaller (e.g. 5 pages) for this command to stay within AI context limits?
2. **Empty pages** — Should pages with very little text (< N characters) be skipped automatically?
3. **Cost awareness** — Sending full page text to paid APIs (ChatGPT, Gemini) is significantly more expensive than sending only highlights. Should we warn the user or show estimated token counts?
