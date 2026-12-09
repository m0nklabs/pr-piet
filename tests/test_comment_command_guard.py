"""Unit-tests voor de commando-guard op issue-comments.

De guard moet exact zo streng zijn als pr-agent, want een comment die er door
de guard komt maar door pr-agent genegeerd wordt, levert een rode run zonder
review (oelala #256, 2026-12-03: de comment eindigde met een regel
"/review requested; the review of the current head is …").

Run: python3 -m unittest tests.test_comment_command_guard -v
"""

from __future__ import annotations

import pathlib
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
            snippet = "\n".join(lines)
            self.assertIn(
                "proceed=", snippet,
                "de extractie pakte een verkeerd blok — is de YAML-vorm van de guard veranderd?",
            )
            snippets.append(snippet)
            search_from = end
        return snippets

    def _run_guard(self, body: str, snippet: str) -> str:
        import subprocess
        import tempfile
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
        snippets = self._guard_snippets()
        self.assertGreaterEqual(len(snippets), 2, "beide guards moeten getest worden")
        for snippet in snippets:
            for body in cases:
                with self.subTest(body=body):
                    self.assertIn(
                        f"proceed={'true' if has_command(body) else 'false'}",
                        self._run_guard(body, snippet),
                    )

    def test_no_guard_scans_every_line(self):
        """De invariant, onafhankelijk van stapnamen en YAML-vorm.

        Elke grep over COMMENT_BODY moet de `grep -m1 -v` zijn die de eerste
        niet-lege regel pakt. Een guard die de hele body scant — ook een DERDE
        met een andere naam, of een die de extractie hierboven mist — valt hier
        door de mand.
        """
        yaml_text = self.WORKFLOW.read_text()
        offenders = [
            line.strip()
            for line in yaml_text.splitlines()
            if '"$COMMENT_BODY" | grep' in line
            and "grep -m1 -v '^[[:space:]]*$'" not in line
        ]
        self.assertEqual(offenders, [], f"guard scant nog de hele body: {offenders}")

    def test_review2_routing_reaches_the_tier1_guard(self):
        """De /review2-tak is een eigen pad: die moet `command=review2` geven."""
        tier1 = self._guard_snippets()[-1]
        for body in ("/review2", "/review2=moonshotai/kimi-k3"):
            with self.subTest(body=body):
                self.assertIn("command=review2", self._run_guard(body, tier1))
        self.assertIn("command=agent", self._run_guard("/review", tier1))
        self.assertIn("command=", self._run_guard("geen commando", tier1))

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


class TestNoInlineCommentBody(unittest.TestCase):
    """Een comment-body mag NOOIT inline in een run-block staan.

    Regressie op #20: `case "${{ github.event.comment.body }}" in` liet een
    comment met `$(...)` uitvoeren met de rechten van de review-job. De body
    hoort via `env:` te gaan, zoals elders in het bestand al gebeurt.
    """

    @staticmethod
    def _workflow():
        import pathlib
        import yaml
        path = pathlib.Path(__file__).resolve().parents[1] / ".github/workflows/reusable-pr-piet.yml"
        return yaml.safe_load(path.read_text(encoding="utf-8"))

    def test_no_run_block_interpolates_the_comment_body(self):
        offenders = []
        for job, spec in (self._workflow().get("jobs") or {}).items():
            for step in spec.get("steps") or []:
                run = step.get("run") or ""
                if "github.event.comment.body" in run:
                    offenders.append(f"{job}/{step.get('name', '?')}")
        self.assertEqual(offenders, [],
                         "comment-body hoort via env:, niet inline in run:")

    def test_a_broken_detector_fails_closed(self):
        """Lukt de detectie niet, dan geldt de review als incrementeel.

        "Onbekend" mag nooit als "volledig" gelden: dan ruimt de opruiming
        threads op met een halve bevindingenset (bevinding op #20).
        """
        import subprocess
        run = next(r for r in [
            step.get("run") or ""
            for spec in (self._workflow().get("jobs") or {}).values()
            for step in spec.get("steps") or []
        ] if 'incremental_flag="--incremental"' in r)
        block = run[run.index("detect_rc=0"):run.index("--pr-number")]
        block = block.replace("pr-piet/scripts/detect_incremental.py",
                              "/nonexistent/detect_incremental.py")
        script = ('incremental_flag=""\n' + block
                  + '\nprintf "%s" "$incremental_flag"')
        out = subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True,
            env={"PATH": "/usr/bin:/bin", "COMMENT_BODY": "/review"})
        self.assertEqual(out.stdout, "--incremental",
                         "een kapotte detector moet niet opruimen")


    def test_a_crashing_detector_fails_closed(self):
        """Een crash geeft exit 1; dat mag geen 'volledig' zijn."""
        import subprocess
        import tempfile
        run = next(r for r in [
            step.get("run") or ""
            for spec in (self._workflow().get("jobs") or {}).values()
            for step in spec.get("steps") or []
        ] if 'incremental_flag="--incremental"' in r)
        block = run[run.index("detect_rc=0"):run.index("--pr-number")]
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
            fh.write("raise SystemExit(1)\n")
            crashing = fh.name
        try:
            block = block.replace("pr-piet/scripts/detect_incremental.py", crashing)
            script = ('incremental_flag=""\n' + block
                      + '\nprintf "%s" "$incremental_flag"')
            out = subprocess.run(
                ["bash", "-c", script], capture_output=True, text=True,
                env={"PATH": "/usr/bin:/bin", "COMMENT_BODY": "/review"})
            self.assertEqual(out.stdout, "--incremental",
                             "een crash (exit 1) mag niet als volledig gelden")
        finally:
            import os
            os.unlink(crashing)

    def test_the_incremental_flag_is_computed_from_env(self):
        runs = [step.get("run") or ""
                for spec in (self._workflow().get("jobs") or {}).values()
                for step in spec.get("steps") or []]
        flagged = [r for r in runs if 'incremental_flag="--incremental"' in r]
        self.assertTrue(flagged, "de incrementele vlag wordt niet meer gezet")
        for run in flagged:
            self.assertNotIn("github.event.comment.body", run,
                             "de body mag niet inline staan")
            # Token-scan over de hele body: over-detecteren is veilig,
            # onder-detecteren niet (bevindingen op #20).
            # De detector volgt shlex EN str.split van de fork.
            self.assertIn("detect_incremental.py", run)

    def test_the_flag_survives_every_command_shape(self):
        """Een gemiste -i laat een DELTA-review als volledig opruimen.

        Daarom een token-scan over de hele body in plaats van een
        eerste-regel-parse: over-detecteren is veilig (niet opruimen),
        onder-detecteren is fout (#20).
        """
        import subprocess
        run = next(r for r in [
            step.get("run") or ""
            for spec in (self._workflow().get("jobs") or {}).values()
            for step in spec.get("steps") or []
        ] if 'incremental_flag="--incremental"' in r)
        start = run.index("detect_rc=0")
        block = run[start:run.index("--pr-number")]
        # In de workflow staat de clone als pr-piet/ in de workspace; in de test
        # wijst hetzelfde script naar onze eigen checkout.
        root = pathlib.Path(__file__).resolve().parents[1]
        block = block.replace("pr-piet/scripts/detect_incremental.py",
                              str(root / "scripts/detect_incremental.py"))
        script = 'incremental_flag=""\n' + block + '\nprintf "%s" "$incremental_flag"'
        cases = (
            ("/review -i", "--incremental"),
            ("/review2 -i", "--incremental"),
            ("/review=z-ai/glm-5.3 -i", "--incremental"),
            ("/review2=moonshotai/kimi-k3 -i", "--incremental"),
            ("  /review -i", "--incremental"),
            ("/review -i\r", "--incremental"),        # trailing CR
            ("/review\n-i", "--incremental"),          # -i op een latere regel
            ("\x0b/review -i", "--incremental"),       # VT
            ("/review", ""),
            ("non-issue", ""),
            ("/review $(echo -i)", ""),
            ("/review -i $(touch /tmp/pr-piet-canary-x)", "--incremental"),
            # Unicode-spaties: bash' [[:space:]] kent ze niet, pr-agent's
            # splitser wel -- dus zonder de PCRE-tak zou dit openvallen (#20).
            ("/review \u2009-i", "--incremental"),
            ("/review \u00a0-i", "--incremental"),
            ("/review \u2002-i", "--incremental"),
        )
        for body, expected in cases:
            with self.subTest(body=body):
                out = subprocess.run(
                    ["bash", "-c", script], capture_output=True, text=True,
                    env={"PATH": "/usr/bin:/bin", "COMMENT_BODY": body},
                )
                self.assertEqual(out.stdout, expected, out.stderr)
                self.assertNotIn("PWNED", out.stderr)
        self.assertFalse(__import__("pathlib").Path("/tmp/pr-piet-canary-x").exists(),
                         "de body voerde een commando uit")
