"""Unit-tests voor de rc-3 faal-safe in submit_review.main() — het pad
"review-commando draaide maar pr-agent postte gar niets".

Aanleiding (journal 2026-11-02/03 + voorstel 2, goedgekeurd 2026-11-18): bij
een parse-faal op een éérste review bestond een pad waarin submit_review
stil exittte met 0 → groene run zónder review (schending harde regel 2).

main() heeft netwerkafhankelijkheden (GITHUB_TOKEN check komt vóór het pad),
dus deze tests roepen main() met afwezige env en vangen de return vóór het
API-deel: het doel-pad (leeg signaal) ligt ná de env-check, dus we mocken
sys.argv en de env via unittest.mock.patch en patchen de netwerkfuncties
stub.

Run: python3 -m unittest tests.test_submit_review_silent_degradation -v
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import submit_review  # noqa: E402


def _run_main(argv_extra: list[str]) -> int:
    """Roep submit_review.main() aan met minimale (gestubde) omgeving."""
    base_argv = [
        "submit_review.py",
        "--pr-number", "42",
        "--since", "2026-11-18T00:00:00Z",
    ] + argv_extra
    env = {
        "GITHUB_TOKEN": "stub-token",
        "GITHUB_REPOSITORY": "m0nklabs/pr-piet-test",
    }
    with mock.patch.object(sys, "argv", base_argv), \
         mock.patch.dict(os.environ, env, clear=False), \
         mock.patch.object(submit_review, "fetch_issue_comments", return_value=[]), \
         mock.patch.object(submit_review, "get_pr_head_sha", return_value="a" * 40):
        return submit_review.main()


class TestSilentDegradationFailsClosed(unittest.TestCase):
    def test_no_signal_at_all_is_rc3(self):
        """Geen JSON, geen body, geen stale, geen failure-comment → rc 3."""
        rc = _run_main([])
        self.assertEqual(rc, 3)

    def test_no_body_mode_stays_rc0(self):
        """--no-body zonder JSON is by design een no-op (rc 0)."""
        rc = _run_main(["--no-body"])
        self.assertEqual(rc, 0)

    def test_with_review_json_still_proceeds(self):
        """Met verse JSON doorloopt main() de normale route — geen rc 3 en
        geen rc 0-haar; de env-mock voorkomt de echte POST."""
        json_path = Path(__file__).resolve().parents[1] / ".scratch" / "test_review.json"
        json_path.parent.mkdir(exist_ok=True)
        json_path.write_text(
            '{"review": {"key_issues_to_review": [{"issue_header": '
            '"[backlog] Ok", "issue_content": "c", "relevant_file": "a.py", '
            '"start_line": 1, "end_line": 1}]}}',
            encoding="utf-8",
        )
        with mock.patch.object(submit_review, "get_added_lines_per_file",
                               return_value={}), \
             mock.patch.object(submit_review, "_request",
                               return_value={"id": 1}) as posted, \
             mock.patch.object(submit_review, "find_reviews_for_head",
                               return_value=[]), \
             mock.patch.object(submit_review, "latest_findings_state",
                               return_value=[]):
            rc = _run_main(["--review-json", str(json_path)])
        self.assertEqual(rc, 0)
        posted.assert_called_once()

    def test_approve_refused_falls_back_to_comment(self):
        """Een schone review probeert APPROVE; weigert GitHub dat ("GitHub
        Actions is not permitted to approve pull requests"), dan moet er een
        COMMENT volgen in plaats van een groene run zonder enige review.

        Aanleiding 2026-12-01: m0nklabs/pr-piet stond op
        can_approve_pull_request_reviews=false, waardoor een finding-vrije
        review NUL review opleverde terwijl de status-thread "no findings" zei.
        """
        json_path = Path(__file__).resolve().parents[1] / ".scratch" / "test_review_clean.json"
        json_path.parent.mkdir(exist_ok=True)
        json_path.write_text('{"review": {"key_issues_to_review": []}}', encoding="utf-8")

        refused = RuntimeError(
            'GitHub API 422: {"message":"Unprocessable Entity",'
            '"errors":["GitHub Actions is not permitted to approve pull requests."]}'
        )
        calls = []

        def fake_request(method, url, token, payload=None, *a, **kw):
            calls.append(dict(payload or {}))
            if len(calls) == 1:
                raise refused
            return {"id": 2, "html_url": "https://example.test/r/2"}

        with mock.patch.object(submit_review, "get_added_lines_per_file",
                               return_value={}), \
             mock.patch.object(submit_review, "_request",
                               side_effect=fake_request), \
             mock.patch.object(submit_review, "find_reviews_for_head",
                               return_value=[]), \
             mock.patch.object(submit_review, "latest_findings_state",
                               return_value=[]):
            rc = _run_main(["--review-json", str(json_path)])

        self.assertEqual(rc, 0, "de terugval moet slagen, niet stil eindigen")
        self.assertEqual(len(calls), 2, "één geweigerde APPROVE + één terugval")
        self.assertEqual(calls[0].get("event"), "APPROVE")
        self.assertEqual(calls[1].get("event"), "COMMENT",
                         "de terugval moet een review opleveren, geen tweede APPROVE")

    def test_approve_and_comment_both_refused_returns_rc1(self):
        """Mislukt óók de COMMENT-terugval, dan is er nog steeds geen review.

        rc 1 betekent: er is géén review gepost. Let op — de workflow vertaalt
        rc 1 op dit moment NIET naar een rode run (alleen rc 3 doet dat, zie
        reusable-pr-piet.yml), dus dit pad eindigt groen zonder review. Deze
        test legt de code-contract vast; het rood maken van rc 1 is een
        aparte, org-brede beslissing.
        """
        json_path = Path(__file__).resolve().parents[1] / ".scratch" / "test_review_clean2.json"
        json_path.parent.mkdir(exist_ok=True)
        json_path.write_text('{"review": {"key_issues_to_review": []}}', encoding="utf-8")

        calls = []

        def fake_request(method, url, token, payload=None, *a, **kw):
            calls.append(dict(payload or {}))
            raise RuntimeError(
                'GitHub API 422: {"errors":["GitHub Actions is not permitted '
                'to approve pull requests."]}'
            )

        with mock.patch.object(submit_review, "get_added_lines_per_file",
                               return_value={}), \
             mock.patch.object(submit_review, "_request",
                               side_effect=fake_request), \
             mock.patch.object(submit_review, "find_reviews_for_head",
                               return_value=[]), \
             mock.patch.object(submit_review, "latest_findings_state",
                               return_value=[]):
            rc = _run_main(["--review-json", str(json_path)])

        self.assertEqual(rc, 1, "geen review betekent een niet-schone uitkomst")
        self.assertEqual([c.get("event") for c in calls], ["APPROVE", "COMMENT"],
                         "eerst APPROVE, dan precies één COMMENT-terugval")


if __name__ == "__main__":
    unittest.main()
