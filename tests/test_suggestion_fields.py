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


if __name__ == "__main__":
    unittest.main()
