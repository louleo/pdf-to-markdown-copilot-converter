"""GitHub Copilot AI provider.

Uses the GitHub Copilot CLI programmatic interface (``copilot -p``).
Requires the ``copilot`` CLI to be installed and authenticated.
See https://docs.github.com/en/copilot/concepts/agents/copilot-cli/about-copilot-cli
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile

from src.ai_formatter import register_provider

logger = logging.getLogger(__name__)


class CopilotProvider:
    """AI formatter backed by the GitHub Copilot CLI."""

    name: str = "copilot"

    def format(self, extracted_text: str, prompt: str) -> str:
        copilot_bin = shutil.which("copilot")
        if copilot_bin is None:
            raise EnvironmentError(
                "The 'copilot' CLI was not found on PATH. "
                "Install it: https://docs.github.com/en/copilot/how-tos/set-up/install-copilot-cli"
            )

        # Have copilot write its output to a temp file so we reliably
        # capture the full formatted result.
        tmp_dir = tempfile.mkdtemp(prefix="copilot_")
        output_path = os.path.join(tmp_dir, "output.md")

        try:
            cli_prompt = (
                f"{prompt}\n\n"
                f"Write your complete response to {output_path}. "
                f"Do not include any explanation outside the file."
            )

            result = subprocess.run(
                [
                    copilot_bin, "-p", cli_prompt,
                    "-s",
                    "--model", "claude-sonnet-4",
                    "--allow-tool", "write",
                ],
                capture_output=True,
                text=True,
                timeout=500,
                cwd=tmp_dir,  # Run from temp dir to prevent reading workspace files
            )

            if result.returncode != 0:
                stderr = result.stderr.strip()
                raise RuntimeError(
                    f"Copilot CLI exited with code {result.returncode}: {stderr}"
                )

            if not os.path.exists(output_path):
                # Fallback: copilot may have printed to stdout instead.
                output = result.stdout.strip()
                logger.debug("Copilot did not create output file, using stdout (%d chars)", len(output))
                if not output:
                    stderr_info = result.stderr.strip()
                    raise RuntimeError(
                        "Copilot CLI produced no output file and empty stdout."
                        + (f" stderr: {stderr_info}" if stderr_info else "")
                    )
                return output

            with open(output_path, "r", encoding="utf-8") as f:
                output = f.read().strip()

            if not output:
                logger.warning("Copilot CLI wrote an empty output file — the AI may have found nothing to select.")
                return ""

            return output

        finally:
            # Clean up temp files.
            for p in (output_path,):
                try:
                    os.remove(p)
                except OSError:
                    pass
            try:
                os.rmdir(tmp_dir)
            except OSError:
                pass


# Auto-register when the module is imported.
register_provider("copilot", CopilotProvider)
