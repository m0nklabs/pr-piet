"""Unit-tests voor de commando-guard op issue-comments.

De guard moet exact zo streng zijn als pr-agent, want een comment die er door
de guard komt maar door pr-agent genegeerd wordt, levert een rode run zonder
review (oelala #256, 2026-12-03: de comment eindigde met een regel
"/review requested; the review of the current head is …").

Run: python3 -m unittest tests.test_comment_command_guard -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from comment_command_guard import first_content_line, has_command  # noqa: E402


class TestHasCommand(unittest.TestCase):
    def test_plain_command(self):
        self.assertTrue(has_command("/review"))
        self.assertTrue(has_command("/review please look at the migration"))
        self.assertTrue(has_command("/review -i"))

    def test_model_override(self):
        self.assertTrue(has_command("/review=z-ai/glm-5.3"))
        self.assertTrue(has_command("/review2=moonshotai/kimi-k3"))
        self.assertTrue(has_command("/review2"))

    def test_other_pr_agent_commands(self):
        for body in ("/improve", "/describe", "/ask why", "/help"):
            self.assertTrue(has_command(body), body)

    def test_leading_blank_lines_still_count(self):
        self.assertTrue(has_command("\n\n   \n/review"))

    def test_indented_command_counts(self):
        self.assertTrue(has_command("   /review"))

    def test_conversation_that_mentions_the_command_does_not_count(self):
        """De regressie van oelala #256: het commando staat op regel 16."""
        body = (
            "Revived, because a project survey found that this pull request is\n"
            "the canonical implementation and a newer one duplicated it.\n"
            "\n"
            "State of this branch before today: opened 2026-11-13, no review.\n"
            "\n"
            "/review requested; the review of the current head is what this needs now.\n"
        )
        self.assertFalse(has_command(body))
        self.assertEqual(first_content_line(body)[:7], "Revived")

    def test_bare_mention_in_prose_does_not_count(self):
        self.assertFalse(has_command("I think /review would help here."))
        self.assertFalse(has_command("see /improve"))

    def test_empty_body(self):
        self.assertFalse(has_command(""))
        self.assertFalse(has_command("   \n\n  "))

    def test_command_without_separator_is_not_a_command(self):
        """/reviewing is not /review (the old regex required a separator)."""
        self.assertFalse(has_command("/reviewing the diff"))
        self.assertFalse(has_command("/improvements"))


class TestWorkflowGuardStep(unittest.TestCase):
    """Voer het ECHTE guard-blok uit de workflow uit.

    De guard draait vóór de checkout, dus de logica staat inline in de YAML.
    Deze test haalt dat blok eruit en draait het met bash, zodat de inline-
    versie niet stil kan afwijken van scripts/comment_command_guard.py.
    """

    WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/reusable-pr-piet.yml"

    def _guard_snippets(self) -> list[str]:
        """Alle guard-stappen uit de workflow, als uitvoerbare bash.

        Er zijn er TWEE — een in de map-job en een in review_tier1 — en de
        tweede bepaalt wat de review doet. Een eerdere versie van deze test
        pakte alleen de eerste, waardoor de tier-1-guard ongefixt kon blijven
        (bevinding op pr-piet #14).
        """
        yaml_text = self.WORKFLOW.read_text()
        marker = "      - name: Commando-guard (issue_comment)"
        snippets = []
        search_from = 0
        while True:
            try:
                start = yaml_text.index(marker, search_from)
            except ValueError:
                break
            run_start = yaml_text.index("        run: |", start) + len("        run: |\n")
            end = yaml_text.index("      - name:", run_start)
            lines = []
            for line in yaml_text[run_start:end].splitlines():
                lines.append(line[10:] if line.startswith(" " * 10) else line)
            snippets.append("\n".join(lines))
            search_from = end
        assert len(snippets) >= 2, f"verwacht minstens twee guard-stappen, vond {len(snippets)}"
        return snippets

    def _guard_snippet(self) -> str:
        """De guard die de review bestuurt (de laatste in het bestand)."""
        return self._guard_snippets()[-1]

    def _run_guard(self, body: str, snippet: str | None = None) -> str:
        import subprocess
        import tempfile
        snippet = snippet if snippet is not None else self._guard_snippet()
        with tempfile.NamedTemporaryFile("w", suffix=".out", delete=False) as handle:
            out_path = handle.name
        try:
            script = f'export GITHUB_OUTPUT="{out_path}"\n' + snippet
            subprocess.run(
                ["bash", "-e", "-c", script],
                env={"PATH": "/usr/bin:/bin", "COMMENT_BODY": body, "EVENT_NAME": "issue_comment"},
                capture_output=True,
                text=True,
                timeout=30,
            )
            return Path(out_path).read_text()
        finally:
            Path(out_path).unlink(missing_ok=True)

    def test_real_guard_agrees_with_the_helper(self):
        cases = [
            "/review",
            "/review -i",
            "/review=z-ai/glm-5.3",
            "/review2",
            "\n\n/review",
            "   /review",
            "I think /review would help here.",
            "see /improve",
            "Revived, because a survey found this is canonical.\n\n"
            "/review requested; the review of the current head is what this needs now.",
            "/reviewing the diff",
            "gewoon een opmerking zonder commando",
        ]
        for snippet in self._guard_snippets():
            for body in cases:
                with self.subTest(body=body, step=snippet.splitlines()[0][:40]):
                    self.assertIn(
                        f"proceed={'true' if has_command(body) else 'false'}",
                        self._run_guard(body, snippet),
                    )

    def test_real_guard_skips_the_oelala_256_comment(self):
        body = (
            "Revived, because a project survey found that **this pull request is the\n"
            "canonical implementation** and a newer one duplicated it.\n\n"
            "/review requested; the review of the current head is what this needs now.\n"
        )
        for snippet in self._guard_snippets():
            self.assertIn("proceed=false", self._run_guard(body, snippet))


if __name__ == "__main__":
    unittest.main()
