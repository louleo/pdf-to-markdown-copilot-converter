"""CLI entry point for the PDF-to-Markdown converter."""

from __future__ import annotations

import importlib
import logging
import sys
from pathlib import Path

import click

from src.ai_formatter import HIGHLIGHT_PROMPT, format_with_ai, list_providers
from src.audit_logger import copy_to_audit, log_entry
from src.cross_page_merger import merge_cross_page_highlights
from src.input_source import get_source
from src.markdown_writer import append_markdown, build_markdown, clean_final_output, get_output_path, write_markdown
from src.pdf_processor import process_pdf, process_pdf_chunked, extract_pages_text_chunked

# ---------------------------------------------------------------------------
# Eagerly import all built-in providers so they auto-register.
# ---------------------------------------------------------------------------
_PROVIDER_MODULES = [
    "src.providers.copilot",
    "src.providers.gemini",
    "src.providers.chatgpt",
]

for _mod in _PROVIDER_MODULES:
    try:
        importlib.import_module(_mod)
    except Exception:  # noqa: BLE001
        pass  # Provider may not be usable (missing deps / keys), that's fine.

# ---------------------------------------------------------------------------

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _parse_page_range(pages: str | None) -> tuple[int, int | None]:
    """Parse a page range string like '1-50' into (start, end)."""
    page_start = 1
    page_end = None
    if pages:
        parts = pages.split("-")
        page_start = int(parts[0])
        page_end = int(parts[1]) if len(parts) > 1 else page_start
    return page_start, page_end


# ---------------------------------------------------------------------------
# CLI group
# ---------------------------------------------------------------------------

class _DefaultGroup(click.Group):
    """Click group that falls back to the 'highlights' command when invoked
    without an explicit sub-command, preserving backward compatibility."""

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        # If the first arg looks like an option (starts with '-') or there is
        # no sub-command name in the args, prepend the default command.
        if args and args[0] not in self.commands:
            args = ["highlights"] + args
        return super().parse_args(ctx, args)


@click.group(cls=_DefaultGroup)
def cli() -> None:
    """PDF-to-Markdown converter."""


@cli.command()
@click.option(
    "--input", "input_ref",
    required=True,
    help="Path to a local PDF file or a gdrive:// reference.",
)
@click.option(
    "--ai-provider",
    default=None,
    type=click.Choice(list_providers() or ["copilot", "gemini", "chatgpt"], case_sensitive=False),
    help="AI provider for formatting (default: fallback / no AI).",
)
@click.option(
    "--output-dir",
    default="output",
    type=click.Path(),
    help="Directory for the generated Markdown file.",
)
@click.option(
    "--chunk-size",
    default=10,
    type=int,
    help="Number of pages to process per chunk (default: 10).",
)
@click.option(
    "--pages",
    default=None,
    type=str,
    help="Page range to process, e.g. '1-50' or '10-25' (default: all).",
)
@click.option(
    "--verbose", "-v",
    is_flag=True,
    help="Enable verbose / debug logging.",
)
def highlights(input_ref: str, ai_provider: str | None, output_dir: str, chunk_size: int, pages: str | None, verbose: bool) -> None:
    """Convert highlighted PDF text into well-structured Markdown notes."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )

    # 1. Resolve input source.
    source = get_source(input_ref)
    try:
        pdf_path = source.fetch(input_ref)
    except (FileNotFoundError, ValueError, NotImplementedError) as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)

    # 2. Audit: copy original file and log start.
    audit_name = copy_to_audit(pdf_path)
    log_entry(
        original_filename=pdf_path.name,
        audit_filename=audit_name,
        status="started",
    )

    try:
        # 3. Process PDF in chunks: extract → merge → AI format → write.
        click.echo(f"Processing: {pdf_path.name}")
        out_path = get_output_path(pdf_path.name, Path(output_dir))

        # Clear any previous content.
        out_path.write_text("", encoding="utf-8")

        # Parse page range.
        page_start, page_end = _parse_page_range(pages)

        chunk_num = 0
        # Carry forward headings from skipped chunks as HeadingEntry objects
        # so build_markdown's merge-sort can include them.
        from src.pdf_processor import HeadingEntry
        pending_headings: list[HeadingEntry] = []

        for chunk_pages in process_pdf_chunked(pdf_path, chunk_size=chunk_size, page_start=page_start, page_end=page_end):
            chunk_num += 1

            # 3a. Merge cross-page highlights within the chunk.
            chunk_pages, merged = merge_cross_page_highlights(chunk_pages)

            # Collect headings from chunks without highlights.
            has_highlights = any(p.highlights for p in chunk_pages) or merged
            if not has_highlights:
                for p in chunk_pages:
                    pending_headings.extend(p.headings)
                page_range = f"{chunk_pages[0].page}–{chunk_pages[-1].page}"
                click.echo(f"  Chunk {chunk_num} (pages {page_range}) — no highlights, skipping")
                continue

            # Inject pending headings into the first page of this chunk.
            if pending_headings:
                first_page = chunk_pages[0]
                first_page.headings = pending_headings + first_page.headings
                pending_headings = []

            # 3b. Build raw Markdown for this chunk.
            raw_md = build_markdown(chunk_pages, merged)

            # 3c. Format with AI (or fallback).
            page_range = f"{chunk_pages[0].page}–{chunk_pages[-1].page}"
            click.echo(f"  Chunk {chunk_num} (pages {page_range}) …")
            formatted_md = format_with_ai(raw_md, provider_name=ai_provider)

            # 3d. Append to output file.
            append_markdown(formatted_md + "\n\n", out_path)

        click.echo(f"Output written to: {out_path}")

        # 8. Update audit log.
        log_entry(
            original_filename=pdf_path.name,
            audit_filename=audit_name,
            status="completed",
            output_file=str(out_path),
        )

    except Exception as exc:
        log_entry(
            original_filename=pdf_path.name,
            audit_filename=audit_name,
            status="failed",
            error=str(exc),
        )
        click.echo(f"Error during processing: {exc}", err=True)
        sys.exit(1)


# ---------------------------------------------------------------------------
# ai-highlight command
# ---------------------------------------------------------------------------

@cli.command("ai-highlight")
@click.option(
    "--input", "input_ref",
    required=True,
    help="Path to a local PDF file or a gdrive:// reference.",
)
@click.option(
    "--ai-provider",
    required=True,
    type=click.Choice(list_providers() or ["copilot", "gemini", "chatgpt"], case_sensitive=False),
    help="AI provider to select key passages.",
)
@click.option(
    "--output-dir",
    default="output",
    type=click.Path(),
    help="Directory for the generated Markdown file.",
)
@click.option(
    "--chunk-size",
    default=5,
    type=int,
    help="Number of pages per chunk (default: 5 — smaller than highlights due to full text).",
)
@click.option(
    "--pages",
    default=None,
    type=str,
    help="Page range to process, e.g. '1-50' or '10-25' (default: all).",
)
@click.option(
    "--verbose", "-v",
    is_flag=True,
    help="Enable verbose / debug logging.",
)
def ai_highlight(input_ref: str, ai_provider: str, output_dir: str, chunk_size: int, pages: str | None, verbose: bool) -> None:
    """Use AI to select key passages from PDF pages (no highlights needed)."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )

    # 1. Resolve input source.
    source = get_source(input_ref)
    try:
        pdf_path = source.fetch(input_ref)
    except (FileNotFoundError, ValueError, NotImplementedError) as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)

    # 2. Audit: copy original file and log start.
    audit_name = copy_to_audit(pdf_path)
    log_entry(
        original_filename=pdf_path.name,
        audit_filename=audit_name,
        status="started",
    )

    try:
        click.echo(f"Processing (AI highlight): {pdf_path.name}")
        out_path = get_output_path(pdf_path.name, Path(output_dir), suffix="_ai")
        out_path.write_text("", encoding="utf-8")

        page_start, page_end = _parse_page_range(pages)

        # Warn if processing a large PDF without a page range.
        import fitz
        _doc = fitz.open(str(pdf_path))
        _total_pages = len(_doc)
        _doc.close()
        effective_pages = (page_end or _total_pages) - page_start + 1
        if pages is None and _total_pages > 50:
            click.echo(
                f"  Warning: PDF has {_total_pages} pages. "
                f"Consider using --pages (e.g. --pages 1-50) to limit scope and cost."
            )

        chunk_num = 0
        for chunk in extract_pages_text_chunked(pdf_path, chunk_size=chunk_size, page_start=page_start, page_end=page_end):
            chunk_num += 1

            # Filter out pages with very little text (title pages, blanks,
            # copyright notices, etc.) \u2014 only keep pages with enough
            # substantive content to be worth sending to the AI.
            _MIN_PAGE_CHARS = 200
            meaningful_pages = [pt for pt in chunk if len(pt.text) >= _MIN_PAGE_CHARS]

            if not meaningful_pages:
                page_range = f"{chunk[0].page}\u2013{chunk[-1].page}"
                click.echo(f"  Chunk {chunk_num} (pages {page_range}) \u2014 no substantive text, skipping")
                continue

            # Build combined text block with headings (only meaningful pages).
            block_parts: list[str] = []
            for pt in meaningful_pages:
                # Collect heading texts to deduplicate from body.
                heading_texts: set[str] = set()
                for h in pt.headings:
                    prefix = "#" * h.level
                    block_parts.append(f"{prefix} {h.text}")
                    ht = h.text.strip().lower()
                    heading_texts.add(ht)
                    # Also add the part after "Chapter N. " or "Part N. "
                    # so "What Is Systems Thinking?" matches even when the
                    # heading is "Chapter 1. What Is Systems Thinking?".
                    import re as _re
                    sub = _re.sub(r'^(chapter|part|section)\s+[\divxlc]+[.:]\s*', '', ht, flags=_re.IGNORECASE)
                    if sub and sub != ht:
                        heading_texts.add(sub)

                # Remove lines from body that duplicate a heading (PDF text
                # often contains "CHAPTER 1\nWhat Is Systems Thinking?" as
                # body text when it's already captured as a bookmark heading).
                if heading_texts and pt.text:
                    cleaned_lines = []
                    for line in pt.text.split("\n"):
                        stripped = line.strip().lower()
                        # Skip lines that match a heading.
                        if stripped and stripped in heading_texts:
                            continue
                        # Skip ALL-CAPS short lines that look like part/chapter
                        # labels (e.g. "PART I", "CHAPTER 1").
                        if line.strip().isupper() and len(line.strip()) < 40:
                            continue
                        cleaned_lines.append(line)
                    body = "\n".join(cleaned_lines).strip()
                else:
                    body = pt.text

                if body:
                    block_parts.append(body)
                block_parts.append("")  # blank line between pages

            raw_text = "\n".join(block_parts)

            # Send to AI with highlight prompt.
            page_range = f"{chunk[0].page}–{chunk[-1].page}"
            click.echo(f"  Chunk {chunk_num} (pages {page_range}) …")
            formatted = format_with_ai(raw_text, provider_name=ai_provider, prompt_template=HIGHLIGHT_PROMPT)

            # Skip empty responses and fallback dumps (ai-highlight needs
            # real AI output, not raw text fallback).
            if not formatted or not formatted.strip():
                continue
            if "AI formatting was unavailable" in formatted:
                click.echo(f"    Skipping chunk {chunk_num} — AI returned no selections")
                continue
            append_markdown(formatted.strip() + "\n\n", out_path)

        # Post-process the final output.
        clean_final_output(out_path)

        click.echo(f"Output written to: {out_path}")

        log_entry(
            original_filename=pdf_path.name,
            audit_filename=audit_name,
            status="completed",
            output_file=str(out_path),
        )

    except Exception as exc:
        log_entry(
            original_filename=pdf_path.name,
            audit_filename=audit_name,
            status="failed",
            error=str(exc),
        )
        click.echo(f"Error during processing: {exc}", err=True)
        sys.exit(1)


if __name__ == "__main__":
    cli()
