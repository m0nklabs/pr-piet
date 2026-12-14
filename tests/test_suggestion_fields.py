"""De Apply-knop werkt met beide fix-velden.

Onze fork vraagt `suggested_fix`; upstream — en dus de gesynchroniseerde fork —
gebruikt `improved_code`. De consumer moet beide lezen, anders verdwijnt de
Apply-knop stil bij de fork-sync.
"""

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import submit_review as sr  # noqa: E402


def _review(**extra):
    issue = {
        "relevant_file": "a.py",
        "start_line": 3,
        "end_line": 4,
        "issue_header": "[backlog] Iets",
        "issue_content": "tekst",
    }
    issue.update(extra)
    return {"review": {"key_issues_to_review": [issue]}}


class TestFixFields(unittest.TestCase):
    def test_our_forks_field_still_works(self):
        body = sr.build_inline_comments(_review(suggested_fix="x = 1"))[0]["body"]
        self.assertIn("```suggestion\nx = 1\n```", body)

    def test_the_synchronised_forks_field_also_works(self):
        body = sr.build_inline_comments(
            _review(existing_code="x = 0", improved_code="x = 1"))[0]["body"]
        self.assertIn("```suggestion\nx = 1\n```", body)

    def test_without_a_fix_there_is_no_fence(self):
        body = sr.build_inline_comments(_review())[0]["body"]
        self.assertNotIn("```suggestion", body)

    def test_an_empty_improved_code_does_not_create_an_empty_fence(self):
        body = sr.build_inline_comments(_review(improved_code="  "))[0]["body"]
        self.assertNotIn("```suggestion", body)

    def test_an_indented_replacement_keeps_its_indentation(self):
        """A fix inside a function must not land at column zero.

        GitHub applies a suggestion verbatim, so stripping the first line's
        indentation silently breaks the code the reviewer offered to fix.
        """
        body = sr.build_inline_comments(
            _review(improved_code="    return value * 2"))[0]["body"]
        fence = "```suggestion" + chr(10) + "    return value * 2" + chr(10) + "```"
        self.assertIn(fence, body)

    def test_surrounding_newlines_are_trimmed_but_indentation_is_not(self):
        nl = chr(10)
        replacement = nl + nl + "    x = 1" + nl + "    y = 2" + nl + nl
        body = sr.build_inline_comments(_review(improved_code=replacement))[0]["body"]
        fence = "```suggestion" + nl + "    x = 1" + nl + "    y = 2" + nl + "```"
        self.assertIn(fence, body)

if __name__ == "__main__":
    unittest.main()
