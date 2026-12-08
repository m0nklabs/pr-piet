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

SELF = "github-actions"


def _thread(tid, *, resolved=False, outdated=False, author=SELF, path="a.py",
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
    def _doomed(self, nodes, active=(), login=SELF):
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


if __name__ == "__main__":
    unittest.main()
