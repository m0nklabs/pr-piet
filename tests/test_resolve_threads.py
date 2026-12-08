"""Unit-tests voor het opruimen van eigen, achterhaalde review-threads.

Aanleiding (melding van de oelala-loop-agent, 2026-12-08): PR-Piet sloot nooit
een thread. Met `required_review_thread_resolution: true` bleef daardoor een
APPROVED PR geblokkeerd — oelala #256 was goedgekeurd op de huidige head en tóch
niet mergebaar; #297 had 8 open threads, 7 daarvan op regels die niet meer in de
diff stonden.

De selectie is bewust smal: alleen threads van DEZE reviewer, met een
herkenbare bevindingskop, die óf outdated zijn óf wier bevinding in deze ronde
niet meer voorkomt.

Run: python3 -m pytest tests/test_resolve_threads.py -q
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import submit_review as sr  # noqa: E402

# REST noemt de actor `github-actions[bot]`, GraphQL `github-actions`. De tests
# gebruiken daarom bewust BEIDE spellingen door elkaar: dat is precies de bug
# die de eerste versie van deze feature ongemerkt no-op maakte (#18).
SELF_REST = "github-actions[bot]"
SELF_GRAPHQL = "github-actions"


def _thread(tid, *, resolved=False, outdated=False, author=SELF_GRAPHQL, path="a.py",
            body="**[verified-bug] Iets**\nuitleg"):
    return {"id": tid, "isResolved": resolved, "isOutdated": outdated, "path": path,
            "comments": {"nodes": [{"author": {"login": author}, "body": body}]}}


def _graphql(nodes):
    return {"repository": {"pullRequest": {"reviewThreads": {"nodes": nodes}}}}


class TestNormalise(unittest.TestCase):
    def test_extracts_the_finding_identity(self):
        threads = sr.normalise_threads(_graphql([
            _thread("T1", path="scripts/x.py", body="**[backlog] Cap overflow**\ntekst"),
        ]))
        self.assertEqual(threads[0]["finding_id"], "scripts/x.py::[backlog] Cap overflow")

    def test_recognises_every_tag(self):
        for tag in ("verified-bug", "hypothetical", "backlog"):
            with self.subTest(tag=tag):
                t = sr.normalise_threads(_graphql([
                    _thread("T", body=f"**[{tag}] Kop**\ntekst")]))[0]
                self.assertEqual(t["finding_id"], f"a.py::[{tag}] Kop")

    def test_foreign_body_has_no_identity(self):
        t = sr.normalise_threads(_graphql([
            _thread("T", author="m0nk111", body="ik vind dit geen bug")]))[0]
        self.assertEqual(t["finding_id"], "", "zonder kop weten we niet wat we sluiten")

    def test_empty_answer_is_safe(self):
        self.assertEqual(sr.normalise_threads({}), [])
        self.assertEqual(sr.normalise_threads({"repository": None}), [])


class TestSelection(unittest.TestCase):
    def _doomed(self, nodes, active=(), login=SELF_REST):
        return sr.threads_to_resolve(sr.normalise_threads(_graphql(nodes)), set(active), login)

    def test_outdated_is_closed(self):
        self.assertEqual(self._doomed([_thread("T1", outdated=True)]), ["T1"])

    def test_finding_that_is_gone_is_closed(self):
        self.assertEqual(self._doomed([_thread("T2")], active=set()), ["T2"])

    def test_finding_that_is_still_there_stays_open(self):
        active = {"a.py::[verified-bug] Iets"}
        self.assertEqual(self._doomed([_thread("T3")], active=active), [])

    def test_human_threads_are_never_touched(self):
        self.assertEqual(self._doomed([_thread("T4", author="m0nk111", outdated=True)]), [])

    def test_already_resolved_is_skipped(self):
        self.assertEqual(self._doomed([_thread("T5", resolved=True)]), [])

    def test_thread_without_identity_and_not_outdated_stays_open(self):
        self.assertEqual(self._doomed([_thread("T6", body="geen kop hier")], active=set()), [])

    def test_without_a_login_nothing_is_closed(self):
        self.assertEqual(self._doomed([_thread("T7")], active=set(), login=""), [])

    def test_everything_together(self):
        nodes = [
            _thread("T1", outdated=True),
            _thread("T2", body="**[backlog] Weg**\ntekst"),
            _thread("T3"),
            _thread("T4", author="m0nk111"),
            _thread("T5", resolved=True),
        ]
        # T1 = regel weg uit de diff; T2 = bevinding niet meer gevonden;
        # T3 = nog actief; T4 = van een mens; T5 = al dicht.
        self.assertEqual(
            self._doomed(nodes, active={"a.py::[verified-bug] Iets"}),
            ["T1", "T2"],
        )

class TestLoginNormalisation(unittest.TestCase):
    """REST en GraphQL noemen dezelfde bot anders; dat mag niet uitmaken."""

    def test_bot_suffix_is_stripped(self):
        self.assertEqual(sr._login_core("github-actions[bot]"), "github-actions")
        self.assertEqual(sr._login_core("github-actions"), "github-actions")
        self.assertEqual(sr._login_core("  m0nk111 "), "m0nk111")

    def test_rest_login_matches_graphql_author(self):
        threads = sr.normalise_threads(_graphql([_thread("T1", outdated=True)]))
        self.assertEqual(
            sr.threads_to_resolve(threads, set(), "github-actions[bot]"), ["T1"],
            "de login uit de REST-respons moet de GraphQL-auteur herkennen",
        )

    def test_human_still_excluded_after_normalisation(self):
        threads = sr.normalise_threads(_graphql([_thread("T1", author="m0nk111")]))
        self.assertEqual(sr.threads_to_resolve(threads, set(), "github-actions[bot]"), [])

    def test_long_header_uses_the_same_hashed_identity_as_the_state(self):
        """Een lange header wordt in de state gehasht; de thread moet matchen."""
        header = "[verified-bug] " + "h" * 5000
        threads = sr.normalise_threads(_graphql([_thread("T1", body=f"**{header}**\ntekst")]))
        state_id = sr._finding_key({"relevant_file": "a.py", "issue_header": header})
        self.assertEqual(threads[0]["finding_id"], state_id)
        self.assertEqual(sr.threads_to_resolve(threads, {state_id}, "github-actions"), [])


class TestCleanupGates(unittest.TestCase):
    def test_allowed_only_when_every_gate_is_open(self):
        self.assertTrue(sr.cleanup_allowed(
            keep_threads=False, state_ok=True, review_is_incremental=False))

    def test_keep_threads_wins(self):
        self.assertFalse(sr.cleanup_allowed(
            keep_threads=True, state_ok=True, review_is_incremental=False))

    def test_broken_state_blocks_cleanup(self):
        """Zonder volledige state is 'niet gevonden' geen bewijs van 'opgelost'."""
        self.assertFalse(sr.cleanup_allowed(
            keep_threads=False, state_ok=False, review_is_incremental=False))

    def test_incremental_review_only_covers_the_delta(self):
        self.assertFalse(sr.cleanup_allowed(
            keep_threads=False, state_ok=True, review_is_incremental=True))

class TestHeaderParsing(unittest.TestCase):
    """De kop wordt niet afgekapt op een '*' binnen de tekst.

    Regressie op #18: met een regex die op de eerste `*` stopte werd
    "**[verified-bug] Reject **kwargs**" gelezen als "[verified-bug] Reject",
    kreeg de thread een andere identiteit dan de state, en sloot de opruiming
    een thread waarvan de bevinding nog bestond.
    """

    def test_plain_header(self):
        self.assertEqual(sr._thread_header("**[verified-bug] Cap bypass**\ntekst"),
                         "[verified-bug] Cap bypass")

    def test_header_with_inner_asterisks(self):
        self.assertEqual(sr._thread_header("**[verified-bug] Reject **kwargs**\ntekst"),
                         "[verified-bug] Reject **kwargs")

    def test_unbolded_or_open_bold_gives_nothing(self):
        for body in ("plain", "**open zonder slot\ntekst", "**\n", ""):
            with self.subTest(body=body):
                self.assertEqual(sr._thread_header(body), "")

    def test_header_identity_survives_inner_asterisks(self):
        header = "[verified-bug] Reject **kwargs"
        threads = sr.normalise_threads(_graphql([
            _thread("T1", body=f"**{header}**\ntekst")]))
        self.assertEqual(threads[0]["finding_id"],
                         sr._finding_key({"relevant_file": "a.py", "issue_header": header}))
        # en dus blijft de thread open zolang de bevinding actief is
        self.assertEqual(sr.threads_to_resolve(threads, {threads[0]["finding_id"]},
                                               "github-actions"), [])


if __name__ == "__main__":
    unittest.main()
