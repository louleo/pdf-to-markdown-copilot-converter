# PDF to Markdown Copilot Converter — Initial Design

## 1. Overview

A tool that converts highlighted text from PDF files into well-structured Markdown notes. The tool leverages AI (GitHub Copilot) to validate extracted content for coherence and to format the output as clean Markdown.

## 2. Goals

- Allow users to provide a PDF file as input.
- Scan the PDF page by page, preserving titles, headers, and highlighted text.
- Convert the extracted data into a Markdown (`.md`) file.
- Use a **pluggable AI provider** (GitHub Copilot CLI, Google Gemini, OpenAI ChatGPT — user's choice) to verify that extracted text is coherent and properly formatted.
- Support multiple input sources: local files and Google Drive (with authentication).
- Handle cross-page highlights gracefully so split annotations are merged into a single logical block.
- Persist every user-provided input in an `audit/` folder for tracking purposes.

## 3. High-Level Architecture

```
┌──────────────────┐     ┌──────────────────┐     ┌─────────────────┐     ┌──────────────┐
│  Input Source     │────▶│  PDF Processor   │────▶│  AI Provider    │────▶│  MD Output   │
│  (local / GDrive)│     │  (extract annot.)│     │  (pluggable)    │     │  (.md file)  │
└──────────────────┘     └──────────────────┘     └─────────────────┘     └──────────────┘
       │                        │                         ▲                       │
       ▼                        ▼                         │                       ▼
┌──────────────┐     ┌──────────────────┐     ┌─────────────────────┐   ┌──────────────┐
│  Audit Log   │     │  Cross-Page      │     │  Provider Registry  │   │  Output Dir  │
│  (audit/)    │     │  Merger          │     │  (Copilot/Gemini/   │   │              │
│              │     │                  │     │   ChatGPT)          │   │              │
└──────────────┘     └──────────────────┘     └─────────────────────┘   └──────────────┘
```

## 4. Component Details

### 4.1 Input Source Handler

- **Responsibility:** Accept a PDF file from the user via one of the supported input sources.
- **Supported Sources:**
  | Source | Description |
  |---|---|
  | **Local file** | Path on the local filesystem (CLI argument, file picker, or drag-and-drop). |
  | **Google Drive** | Google Drive file ID or URL. Requires OAuth 2.0 authentication via a service account or user consent flow. |
- **Source Abstraction:** An `InputSource` interface allows future sources (Dropbox, OneDrive, S3, etc.) to be added without changing the rest of the pipeline.
  ```python
  class InputSource(Protocol):
      def fetch(self, reference: str) -> Path:
          """Download / locate the PDF and return a local Path."""
          ...
  ```
- **Validation:** Verify the file exists and is a valid PDF.
- **Audit:** Copy the original PDF into `audit/` with a timestamped filename for traceability.

### 4.2 PDF Processor

- **Responsibility:** Parse the PDF page by page and extract:
  - **Titles / Headers** — sourced from PDF bookmarks (outline/TOC) when available; falls back to font-size classification.
  - **Highlight Annotations** — PDF highlight annotations (the standard annotation type `/Highlight` stored in the PDF's annotation layer). These are the colored overlays readers add to mark important text.
  - **Page Numbers** — retained as metadata for reference.
- **Technology:** Python `PyMuPDF` (fitz) — excellent support for annotations, bookmarks, and text extraction.
- **Output:** A structured intermediate representation per page containing headings and highlights with vertical positions.

#### Heading Extraction (Two Strategies)

**Strategy 1 — PDF Bookmarks (preferred):**
When the PDF has bookmarks (`doc.get_toc()`), they are the authoritative source for headings. Each bookmark entry has `[level, title, page_number]`.

- Bookmark levels 1–2 → titles (rendered as `###` in markdown)
- Bookmark levels 3+ → headers (rendered as `####` in markdown)
- Each heading's y-position is resolved by calling `page.search_for(title)` to find the exact vertical position of the heading text on the page. This enables correct reading-order interleaving with highlights.

**Strategy 2 — Font-Size Classification (fallback):**
When no bookmarks are available, text blocks are classified by font size:

1. Extract all text blocks with their max font sizes.
2. Identify body text as the **most frequently used** font size.
3. Text blocks with font sizes **larger than body** are headings.
4. Largest above-body size → titles; second-largest → headers.

**Filtering:** The `_is_heading()` filter in `markdown_writer.py` rejects text that looks like body paragraphs misclassified as headings:
- Text longer than 80 characters
- Multi-line text (contains `\n`)
- Text ending with `.` or `…` (sentence endings)

#### Highlight Extraction

Highlights are extracted from PDF annotation layers:

1. Iterate over all annotations on each page (`page.annots()`).
2. Filter for type `PDF_ANNOT_HIGHLIGHT`.
3. Extract the text within the annotation rectangle via `page.get_textbox(rect)`.
4. Fallback: use `annot.info["content"]` if the textbox is empty.
5. Store each highlight with its page number and bounding box coordinates (`x0, y0, x1, y1`), where `y0` is the vertical position used for reading-order sorting.

#### Reading-Order Interleaving

On each page, headings and highlights are interleaved by their vertical position (`y0`), producing output in true reading order. For example, if page 36 has:

- Highlight at y=404 ("Systems thinking is a system of...")
- Heading at y=467 ("Systems Thinking Is a Practice")

The highlight appears first because it's physically above the heading on the page.

#### Cross-Page Highlight Merging

Highlight annotations sometimes span a page break. The cross-page merger addresses this:

1. After extracting annotations from all pages, sort highlights by `(page, y-coordinate)`.
2. For each pair of consecutive highlights on adjacent pages, check:
   - The last highlight on page *N* ends within a configurable margin threshold (default: 72 pt / 1 inch) of the bottom edge **and** the first highlight on page *N+1* starts within the same threshold of the top edge.
   - The two text fragments form an incomplete sentence when taken individually (heuristic: the first fragment does not end with sentence-ending punctuation **and** the second fragment starts with a lowercase letter).
3. When both conditions are met, merge into a single logical block tagged with the originating page range.
4. The merged highlight is stored once and excluded from per-page lists to avoid duplication.

#### Intermediate Data Model (per page)

```python
@dataclass
class HeadingEntry:
    text: str
    level: int       # 1 = title (###), 2 = header (####)
    y_pos: float     # vertical position on page

@dataclass
class HighlightAnnotation:
    text: str
    page: int
    coordinates: dict  # {"x0", "y0", "x1", "y1"}

@dataclass
class PageData:
    page: int
    titles: list[str]                    # backward compat
    headers: list[str]                   # backward compat
    headings: list[HeadingEntry]         # with positions
    highlights: list[HighlightAnnotation]
```

### 4.2.1 Chunked Processing Pipeline

The PDF is processed in chunks of N pages (default: 10, configurable via `--chunk-size`). For each chunk:

```
┌──────────────┐    ┌──────────────┐    ┌──────────────┐    ┌──────────────┐
│  Extract     │───▶│  Merge       │───▶│  Build Raw   │───▶│  AI Format   │───▶ Append to output
│  Pages       │    │  Cross-Page  │    │  Markdown    │    │  (chunk)     │
│  (chunk)     │    │  Highlights  │    │              │    │              │
└──────────────┘    └──────────────┘    └──────────────┘    └──────────────┘
```

**Skipping empty chunks:** Chunks with no highlights are skipped entirely (no AI call), but their headings are carried forward.

**Heading carry-forward:** When a chunk is skipped, only the **most recent** chapter title (L1/L2) is kept — each new title replaces the previous one to avoid accumulating front-matter (Cover, Copyright, TOC, etc.). Section-level headers accumulate under the current title and reset when a new title appears.

**Known limitation:** A section heading on page N may be the correct parent of a highlight on page N+2. Since these may be in different chunks, the section heading context can be lost. The heading carry-forward across chunks partially addresses this, but the AI may still misattribute highlights to the wrong section.

### 4.2.2 Markdown Generation

The `build_markdown()` function produces raw markdown from `PageData`:

1. Determine a document title from the first available title or fall back to "Extracted Notes".
2. For each page:
   - If no highlights and no cross-page merges, carry forward titles/headers to next highlighted page.
   - If highlights exist, interleave headings and highlights by y-position and emit as a page section.
3. Append any cross-page merged highlights section.

### 4.3 AI Formatter (Pluggable Provider)

The AI component is designed as a **replaceable provider** so users can choose the AI backend that best fits their needs. At launch the tool ships with three built-in providers; adding a new one requires only implementing the `AIProvider` interface.

#### Provider Interface

```python
class AIProvider(Protocol):
    name: str  # e.g. "copilot", "gemini", "chatgpt"

    def format(self, extracted_text: str, prompt: str) -> str:
        """Send extracted text + prompt to the AI and return formatted Markdown."""
        ...
```

#### Built-in Providers

| Provider | Backend | Authentication |
|---|---|---|
| **GitHub Copilot CLI** | `copilot` CLI programmatic mode (`copilot -p`) | GitHub CLI auth (pre-authenticated) |
| **Google Gemini** | Gemini API (`generativelanguage.googleapis.com`) | Google API key (`GEMINI_API_KEY`) |
| **OpenAI ChatGPT** | OpenAI Chat Completions API | OpenAI API key (`OPENAI_API_KEY`) |

##### Copilot CLI Provider Details

The Copilot provider invokes the local `copilot` CLI in programmatic mode:

1. Write the prompt to a temp file.
2. Run `copilot -p "<prompt>" -s --model claude-sonnet-4 --allow-tool write` instructing it to write output to a temp file.
3. Read the output file, clean up temps.
4. Fallback: if no output file is created, use stdout.

Uses `--model claude-sonnet-4` and `-s` (silent) for clean output.

The user selects a provider via a CLI flag or configuration file:

```bash
python src/main.py --input doc.pdf --ai-provider gemini
```

#### Provider Registry

A lightweight registry maps provider names to their implementations. New providers can be registered at runtime or via entry points:

```python
PROVIDERS: dict[str, type[AIProvider]] = {
    "copilot": CopilotProvider,
    "gemini":  GeminiProvider,
    "chatgpt": ChatGPTProvider,
}
```

#### Responsibility

1. **Coherence Check** — Send the extracted text to the selected AI provider to verify it reads correctly (e.g., incomplete sentences, OCR artifacts).
2. **Markdown Formatting** — Ask the provider to organise the extracted data into well-structured Markdown with proper heading levels, bullet points, and emphasis.

#### Prompt Template (shared across providers)

```
The following text was extracted from a PDF. Please verify it makes sense,
fix any obvious artifacts, and format it as clean Markdown with proper headings
and bullet points.

---
<extracted text>
---
```

- **Fallback:** If all AI providers are unavailable, produce a basic Markdown file using simple formatting rules (headings from titles, blockquotes for highlights).

### 4.4 Markdown Output Generator

- **Responsibility:** Write the final Markdown content to a `.md` file.
- **Naming Convention:** `<original-filename>_notes.md` placed in an `output/` directory (configurable).
- **Structure:**
  ```markdown
  # <Document Title>

  ## Page 1

  ### <Header>

  > Highlighted: "This is an important highlighted sentence."

  ## Page 2
  ...
  ```

### 4.5 Audit Logger

- **Responsibility:** Record every user interaction for traceability.
- **What is logged:**
  - Original PDF file (copied into `audit/`).
  - Timestamp of the conversion.
  - A manifest file (`audit/log.json` or `audit/log.csv`) recording each run with metadata (filename, timestamp, status, output path).

## 5. Project Structure (Proposed)

```
pdf-to-markdown-copilot-converter/
├── README.md
├── Agents.md                  # Shared requirements for all agents
├── pyproject.toml             # Project metadata & dependencies (uv)
├── uv.lock                    # Locked dependency versions
├── docs/
│   └── design.md              # This document
├── audit/                     # Tracked user inputs and run logs
│   └── .gitkeep
├── output/                    # Generated markdown files (gitignored)
├── src/
│   ├── main.py                # Entry point / CLI
│   ├── input_source.py        # Input source abstraction (local, Google Drive)
│   ├── pdf_processor.py       # PDF parsing and annotation extraction
│   ├── cross_page_merger.py   # Merge highlights that span page boundaries
│   ├── ai_formatter.py        # AI provider interface and registry
│   ├── providers/
│   │   ├── __init__.py
│   │   ├── copilot.py         # GitHub Copilot provider
│   │   ├── gemini.py          # Google Gemini provider
│   │   └── chatgpt.py         # OpenAI ChatGPT provider
│   ├── markdown_writer.py     # Markdown output generation
│   └── audit_logger.py        # Audit logging utilities
├── tests/
│   ├── test_pdf_processor.py
│   ├── test_cross_page_merger.py
│   ├── test_ai_formatter.py
│   └── test_markdown_writer.py
└── .gitignore
```

## 6. Technology Stack

| Component              | Technology                  | Reason                                                       |
|------------------------|-----------------------------|--------------------------------------------------------------|
| Language               | Python 3.10+                | Rich PDF libraries, AI SDK support                           |
| Package Management     | **uv**                      | Fast dependency resolution, lock file, virtual env creation   |
| Virtual Environment    | uv-managed venv             | `uv sync` creates an isolated virtual environment            |
| PDF Parsing            | PyMuPDF (fitz)              | Best annotation + highlight extraction                       |
| AI Integration         | Pluggable provider registry | Copilot CLI, Google Gemini, OpenAI ChatGPT (see §4.3)       |
| Google Drive Access    | `google-api-python-client`  | OAuth 2.0 file download for remote PDFs                      |
| CLI Framework          | `click`                     | Intuitive command-line interface with option groups           |
| Testing                | `pytest`                    | Standard Python test framework                               |

## 7. User Workflow

1. **Install dependencies:** `uv sync` (creates the virtual environment and installs all packages).
2. **Run the tool:**
   ```bash
   # Local file with default AI provider (Copilot)
   uv run python src/main.py --input my_document.pdf

   # Google Drive file with Gemini
   uv run python src/main.py --input gdrive://1aBcDeFgHiJk --ai-provider gemini
   ```
3. The Input Source Handler fetches/locates the PDF and copies it to `audit/` with a timestamp.
4. The PDF Processor extracts titles, headers, and highlight annotations page by page.
5. The Cross-Page Merger detects and joins highlights that span page boundaries.
6. The AI Formatter sends the extracted data to the selected AI provider for coherence and formatting.
7. The Markdown Writer produces `output/my_document_notes.md`.
8. The audit log is updated with the run details.

## 8. Future Enhancements

- **Web UI / Desktop App:** Add a graphical interface for non-technical users.
- **Batch Processing:** Support converting multiple PDFs in one run.
- **Custom Highlight Colours:** Allow users to map highlight colours to different Markdown styles (e.g., yellow = note, red = important).
- **OCR Support:** Integrate Tesseract for scanned PDFs without selectable text.
- **Export Formats:** Support additional output formats (HTML, DOCX) alongside Markdown.

## 9. Open Questions

- Should the tool support PDFs with no highlight annotations (plain text extraction only)?
- What rate limits / token budgets should be enforced per AI provider?
- Should the audit folder be committed to version control or gitignored?
- For Google Drive input, should we support shared drives and team drives?
