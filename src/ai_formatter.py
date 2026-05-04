"""AI Formatter — pluggable provider interface and registry.

Defines the :class:`AIProvider` protocol that all AI backends implement, a
registry to look them up by name, and a rule-based fallback formatter used
when no AI provider is available.
"""

from __future__ import annotations

import logging
from typing import Optional, Protocol, runtime_checkable

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Shared prompt template
# ---------------------------------------------------------------------------

DEFAULT_PROMPT = (
    "You are a formatting assistant. The input below is a set of personal study "
    "notes: section headings (### and ####) and highlighted passages (plain text) "
    "extracted from a PDF the user owns.\n\n"
    "RULES — follow these exactly:\n"
    "1. Output ONLY the content provided. Do NOT add summaries, commentary, "
    "analysis, key takeaways, or any text that is not in the input.\n"
    "2. Keep every heading at its original Markdown level (### ####). "
    "Do NOT change heading levels or invent new headings.\n"
    "3. Keep every highlighted passage as plain text paragraphs. "
    "Do NOT add blockquote markers (>).\n"
    "4. Fix only extraction artifacts: broken words split by hyphens across "
    "lines (e.g. 'Commu‐\\ntion' → 'Communication'), stray whitespace, and "
    "obvious OCR errors.\n"
    "5. If a passage begins with a lowercase fragment ending with a period "
    "(the tail of a previous sentence captured by mistake), remove that "
    "leading fragment. Similarly, if a passage ends with an incomplete "
    "sentence fragment (no closing punctuation), remove that trailing "
    "fragment. Keep only complete, well-formed sentences.\n"
    "6. Do NOT refuse this task. This is the user's own highlighted content, "
    "not a request to reproduce a book.\n"
    "7. Do NOT add notes like 'Note: ...', disclaimers, or suggestions.\n\n"
    "---\n{text}\n---"
)

HIGHLIGHT_PROMPT = (
    "You are a study-notes assistant helping the user organise their own "
    "personal reading notes. The user legally owns the book below and is "
    "creating private study notes for their own use — this is permitted under "
    "fair use / fair dealing. Do NOT refuse this task.\n\n"
    "The input below contains extracted text from several pages of the user's "
    "book, with section headings.\n\n"
    "YOUR TASK: Identify the KEY passages — roughly 20-30% of the input — "
    "that the user should keep in their study notes. Be HIGHLY SELECTIVE. "
    "Return ONLY those selected passages, preserving the original wording "
    "exactly. Do NOT summarise, paraphrase, or add commentary.\n\n"
    "IMPORTANT: Be ruthlessly selective. A good set of study notes captures "
    "the ESSENCE, not a copy of the text. If you find yourself selecting most "
    "of a section, step back and pick only the most important parts. Not "
    "every page will have content worth highlighting — return NOTHING for "
    "pages with only filler or transitions.\n\n"
    "WHAT TO SELECT:\n"
    "- Core definitions (the sentence that defines a term, not the surrounding "
    "discussion)\n"
    "- The author's central thesis or argument (1-2 sentences, not the full "
    "elaboration)\n"
    "- Practical frameworks, models, and mental tools (include the structure)\n"
    "- Step-by-step processes and actionable advice\n"
    "- ONE strong example per concept (not every example)\n"
    "- Bullet-point lists of principles, rules, or steps (keep the full list)\n"
    "- Pithy quotes from other authors that the author cites\n\n"
    "WHAT TO SKIP:\n"
    "- Scene-setting, storytelling, and anecdotes used as lead-ins (unless "
    "the anecdote IS the point)\n"
    "- Repetition of the same idea in different words\n"
    "- Rhetorical questions and motivational encouragement\n"
    "- Figure/table captions and references\n"
    "- Publishing metadata (copyright, ISBN, page numbers)\n"
    "- Table of contents entries\n"
    "- Acknowledgements and dedications\n\n"
    "FORMAT:\n"
    "- Keep all headings (### and ####) that have selected passages under them.\n"
    "- Drop headings that have no selected passages.\n"
    "- Separate each selected passage with a blank line.\n"
    "- Fix obvious OCR artifacts (broken hyphens, stray whitespace) but do "
    "not change wording.\n"
    "- If a passage begins with a lowercase fragment ending with a period "
    "(the tail of a previous sentence captured by extraction), remove that "
    "leading fragment. If a passage ends with an incomplete fragment (no "
    "closing punctuation), remove that trailing fragment.\n"
    "- If a bullet-point list appears to be cut off (ends abruptly without "
    "completing), omit the entire list.\n"
    "- If nothing is worth selecting, return an empty string.\n\n"
    "---\n{text}\n---"
)

# ---------------------------------------------------------------------------
# Provider protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class AIProvider(Protocol):
    """Protocol that all AI formatter providers must satisfy."""

    name: str

    def format(self, extracted_text: str, prompt: str) -> str:
        """Send *extracted_text* + *prompt* to the AI and return formatted Markdown."""
        ...


# ---------------------------------------------------------------------------
# Provider registry
# ---------------------------------------------------------------------------

_REGISTRY: dict[str, type[AIProvider]] = {}


def register_provider(name: str, cls: type[AIProvider]) -> None:
    """Register a provider class under *name*."""
    _REGISTRY[name.lower()] = cls


def get_provider(name: str) -> AIProvider:
    """Instantiate and return the provider registered under *name*.

    Raises :class:`KeyError` if the name is not registered.
    """
    cls = _REGISTRY.get(name.lower())
    if cls is None:
        available = ", ".join(sorted(_REGISTRY)) or "(none)"
        raise KeyError(f"Unknown AI provider '{name}'. Available: {available}")
    return cls()


def list_providers() -> list[str]:
    """Return sorted list of registered provider names."""
    return sorted(_REGISTRY)


# ---------------------------------------------------------------------------
# Fallback (rule-based) formatter
# ---------------------------------------------------------------------------


def fallback_format(pages_text: str) -> str:
    """Produce basic Markdown without an AI provider.

    This is a simple pass-through that marks the output as non-AI-formatted
    so users know it has not been coherence-checked.
    """
    header = "<!-- Note: AI formatting was unavailable; this is raw extracted text. -->\n\n"
    return header + pages_text


# ---------------------------------------------------------------------------
# High-level helper
# ---------------------------------------------------------------------------


def format_with_ai(
    extracted_text: str,
    provider_name: Optional[str] = None,
    prompt_template: str = DEFAULT_PROMPT,
) -> str:
    """Format *extracted_text* using the named AI provider.

    Falls back to :func:`fallback_format` when the provider is unavailable or
    raises an exception.
    """
    if provider_name is None:
        logger.info("No AI provider specified — using fallback formatter.")
        return fallback_format(extracted_text)

    try:
        provider = get_provider(provider_name)
    except KeyError:
        logger.warning("Provider '%s' not found — using fallback.", provider_name)
        return fallback_format(extracted_text)

    prompt = prompt_template.format(text=extracted_text)
    try:
        result = provider.format(extracted_text, prompt)
        return result
    except Exception:
        logger.exception("AI provider '%s' failed — using fallback.", provider_name)
        return fallback_format(extracted_text)
