"""Unit-tests voor het opruimen van eigen, achterhaalde review-threads.

Aanleiding (melding van de oelala-loop-agent, 2026-12-08): PR-Piet sloot nooit
een thread. Met `required_review_thread_resolution: true` bleef daardoor een
APPROVED PR geblokkeerd — oelala #256 was goedgekeurd op de huidige head en tóch
niet mergebaar; #297 had 8 open threads, waarvan 6 op regels die niet meer in de
diff stonden.

De selectie is bewust smal: alleen threads van DEZE bot, met een herkenbare
bevindingskop van een van de drie classificaties, waarvan de bevinding in deze
ronde niet meer voorkomt. "Outdated" alleen is géén grond: een verschoven regel
betekent niet dat de bevinding weg is.

Run: python3 -m pytest tests/test_resolve_threads.py -q
"""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import submit_review as sr  # noqa: E402

# REST noemt de actor `github-actions[bot]`, GraphQL `github-actions`. De tests
# gebruiken daarom bewust BEIDE spellingen door elkaar: dat is precies de bug
# die de eerste versie van deze feature ongemerkt no-op maakte (#18).
SELF_REST = "github-actions[bot]"
SELF_GRAPHQL = "github-actions"


def _thread(tid, *, resolved=False, outdated=False, author=SELF_GRAPHQL, path="a.py",
            body="**[verified-bug] Iets**\nuitleg", typename="Bot"):
    return {"id": tid, "isResolved": resolved, "isOutdated": outdated, "path": path,
            "comments": {"nodes": [
                {"author": {"login": author, "__typename": typename}, "body": body}]}}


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

    def test_outdated_alone_is_not_a_reason(self):
        """Een verschoven regel betekent niet dat de bevinding weg is."""
        self.assertEqual(self._doomed([_thread("T1", outdated=True)], active=set()), ["T1"])
        active = {"a.py::[verified-bug] Iets"}
        self.assertEqual(self._doomed([_thread("T1", outdated=True)], active=active), [],
                         "outdated + nog actief hoort open te blijven")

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
            _thread("T1", body="**[backlog] Ook weg**"),
            _thread("T2", body="**[backlog] Weg**\ntekst"),
            _thread("T3"),
            _thread("T4", author="m0nk111"),
            _thread("T5", resolved=True),
        ]
        # T1 = bevinding niet meer gevonden; T2 = idem;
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

class TestTagAllowlist(unittest.TestCase):
    """Alleen echte bevindingskoppen tellen, niet elke vetgedrukte regel.

    Regressie op #18: `**Suggestion:**` (uit build_suggestion_comments) zou als
    bevindingskop gelden, nooit in de actieve set staan en dus gesloten worden.
    """

    def test_the_three_tags_are_accepted(self):
        for tag in ("[verified-bug]", "[hypothetical]", "[backlog]"):
            with self.subTest(tag=tag):
                self.assertEqual(sr._thread_header(f"**{tag} Kop**\ntekst"), f"{tag} Kop")

    def test_other_bold_headings_are_refused(self):
        for body in ("**Suggestion:**\ncode", "**Samenvatting**", "**Note:** x**"):
            with self.subTest(body=body):
                self.assertEqual(sr._thread_header(body), "")

    def test_a_suggestion_thread_is_never_resolved(self):
        threads = sr.normalise_threads(_graphql([
            _thread("S1", body="**Suggestion:**\ngebruik x in plaats van y")]))
        self.assertEqual(sr.threads_to_resolve(threads, set(), "github-actions"), [])


class TestPagination(unittest.TestCase):
    """De cursor-loop moet doorlopen én stoppen (geen waarschuwing als 'fix')."""

    def _patch(self, pages):
        original = sr._graphql
        calls = {"n": 0}

        def fake(query, token, variables=None):
            index = calls["n"]
            calls["n"] += 1
            calls.setdefault("afters", []).append((variables or {}).get("after"))
            return pages[min(index, len(pages) - 1)]

        sr._graphql = fake
        self.addCleanup(setattr, sr, "_graphql", original)
        return calls

    @staticmethod
    def _page(ids, more, cursor=None):
        return {"repository": {"pullRequest": {"reviewThreads": {
            "pageInfo": {"hasNextPage": more, "endCursor": cursor},
            "nodes": [_thread(i, outdated=True) for i in ids],
        }}}}

    def test_two_pages_are_combined(self):
        calls = self._patch([self._page(["A", "B"], True, "c1"), self._page(["C"], False)])
        threads = sr._fetch_open_threads("m0nklabs/pr-piet", "18", "t")
        self.assertEqual([t["id"] for t in threads], ["A", "B", "C"])
        # De cursor moet écht meegestuurd worden; anders pagineert de test niets.
        self.assertEqual(calls["afters"], [None, "c1"])

    def test_single_page_needs_one_call(self):
        calls = self._patch([self._page(["A"], False)])
        sr._fetch_open_threads("m0nklabs/pr-piet", "18", "t")
        self.assertEqual(calls["n"], 1)

    def test_a_repeating_cursor_does_not_loop(self):
        """De rem zit op de cursor, niet op het aantal threads.

        Een API die hasNextPage blijft zeggen met dezelfde cursor mag niet
        eindeloos doorlopen; dat dezelfde pagina dan twee keer binnenkomt is
        het gevolg van de rem, niet een fout die de test moet afkeuren.
        """
        page = self._page(["A"], True, "same")
        calls = self._patch([page])
        sr._fetch_open_threads("m0nklabs/pr-piet", "18", "t")
        self.assertLessEqual(calls["n"], 2, "mag niet blijven doorgaan")

    def test_missing_cursor_stops(self):
        calls = self._patch([self._page(["A"], True, None)])
        sr._fetch_open_threads("m0nklabs/pr-piet", "18", "t")
        self.assertEqual(calls["n"], 1)


class TestIncrementalGate(unittest.TestCase):
    def test_full_fresh_review_is_allowed(self):
        self.assertFalse(sr.review_is_incremental("## PR-Piet review", True))

    def test_incremental_marker_blocks(self):
        self.assertTrue(sr.review_is_incremental(
            "<!-- pr-agent:review:incremental -->", True))
        self.assertTrue(sr.review_is_incremental("## Incremental PR Reviewer Guide", True))

    def test_the_workflow_flag_always_blocks(self):
        self.assertTrue(sr.review_is_incremental("## PR-Piet review", True, flag=True))

    def test_a_full_review_is_not_blocked_by_a_missing_guide_comment(self):
        """Regressie op oelala #256: publish_output=false betekent geen verse
        guide-comment, en dat mag een volledige review niet als incrementeel
        bestempelen -- anders slaat de opruiming zichzelf altijd af."""
        self.assertFalse(sr.review_is_incremental("## PR-Piet review", False))

    def test_an_empty_body_without_a_comment_counts_as_incremental(self):
        self.assertTrue(sr.review_is_incremental("", False))

class TestBotIdentity(unittest.TestCase):
    """Een mens met dezelfde login als een app mag nooit als "ons" gelden.

    Regressie op #18: `_login_core` stript `[bot]` aan beide kanten, dus
    `mergify` (gebruiker) en `mergify[bot]` (app) werden ononderscheidbaar.
    """

    def test_a_human_with_the_bot_slug_is_not_ours(self):
        threads = sr.normalise_threads(_graphql([
            _thread("H1", author="mergify", typename="User")]))
        self.assertEqual(sr.threads_to_resolve(threads, set(), "mergify[bot]"), [])

    def test_the_real_bot_is_ours(self):
        threads = sr.normalise_threads(_graphql([
            _thread("B1", author="mergify", typename="Bot")]))
        self.assertEqual(sr.threads_to_resolve(threads, set(), "mergify[bot]"), ["B1"])

    def test_github_actions_pair_still_matches(self):
        threads = sr.normalise_threads(_graphql([
            _thread("G1", author="github-actions", typename="Bot")]))
        self.assertEqual(
            sr.threads_to_resolve(threads, set(), "github-actions[bot]"), ["G1"])

class TestPostedByBot(unittest.TestCase):
    """Het type van de poster is de poort, niet de login.

    Regressie op #18: zonder deze toets zou een menselijke PAT met een login die
    op een app-slug lijkt dezelfde opruimrechten krijgen.
    """

    def test_bot_type_is_accepted(self):
        self.assertTrue(sr.posted_by_bot({"user": {"login": "github-actions[bot]",
                                                   "type": "Bot"}}))

    def test_user_type_is_refused(self):
        self.assertFalse(sr.posted_by_bot({"user": {"login": "mergify",
                                                    "type": "User"}}))

    def test_missing_or_null_type_fails_closed(self):
        for posted in (None, {}, {"user": None}, {"user": {}}, {"user": {"type": None}}):
            with self.subTest(posted=posted):
                self.assertFalse(sr.posted_by_bot(posted))


class TestSecondOpinion(unittest.TestCase):
    """Een second opinion mag de threads van tier 1 niet beoordelen."""

    def test_tier2_heading_is_recognised(self):
        self.assertTrue(sr.is_second_opinion("PR-Piet Review (tier 2)"))
        self.assertTrue(sr.is_second_opinion("pr-piet review (TIER 2)"))

    def test_tier1_heading_is_not(self):
        self.assertFalse(sr.is_second_opinion("PR-Piet Review (tier 1)"))
        self.assertFalse(sr.is_second_opinion("PR Reviewer Guide"))

    def test_second_opinion_may_clean_its_own(self):
        """Niet de poort, maar de herkomst beslist: tier 2 ruimt zijn eigen op.

        Een tier-2-thread zou anders nooit meer gesloten worden en een repo met
        verplichte thread-resolutie permanent blokkeren (#18, N1).
        """
        self.assertTrue(sr.cleanup_allowed(
            keep_threads=False, state_ok=True, review_is_incremental=False))

class TestThreadProvenance(unittest.TestCase):
    """Welke tier opende een thread? Zonder dit sloot tier 1 de second opinion.

    Regressie op #18: een volledige tier-1-review sloot threads van tier 2,
    omdat die zijn eigen bevindingen niet herhaalt.
    """

    @staticmethod
    def _with_tier(tid, tier):
        marker = f"\n\n<!-- pr-piet-tier:{tier} -->" if tier else ""
        return sr.normalise_threads(_graphql([
            _thread(tid, body=f"**[verified-bug] Iets**\ntekst{marker}")]))

    def test_marker_is_parsed(self):
        self.assertEqual(self._with_tier("T1", 1)[0]["tier"], 1)
        self.assertEqual(self._with_tier("T2", 2)[0]["tier"], 2)
        self.assertIsNone(self._with_tier("T3", None)[0]["tier"])

    def test_tier1_does_not_close_tier2_threads(self):
        threads = self._with_tier("T2", 2)
        self.assertEqual(sr.threads_to_resolve(threads, set(), "github-actions",
                                               self_tier=1), [])

    def test_tier2_does_not_close_tier1_threads(self):
        threads = self._with_tier("T1", 1)
        self.assertEqual(sr.threads_to_resolve(threads, set(), "github-actions",
                                               self_tier=2), [])

    def test_same_tier_is_closed(self):
        threads = self._with_tier("T1", 1)
        self.assertEqual(sr.threads_to_resolve(threads, set(), "github-actions",
                                               self_tier=1), ["T1"])

    def test_unmarked_legacy_threads_count_as_tier1(self):
        legacy = sr.normalise_threads(_graphql([_thread("L1")]))
        self.assertEqual(sr.threads_to_resolve(legacy, set(), "github-actions",
                                               self_tier=1), ["L1"])
        self.assertEqual(sr.threads_to_resolve(legacy, set(), "github-actions",
                                               self_tier=2), [])

    def test_builder_stamps_the_tier(self):
        data = {"review": {"key_issues_to_review": [{
            "relevant_file": "a.py", "start_line": 1, "end_line": 2,
            "issue_header": "[backlog] Iets", "issue_content": "tekst"}]}}
        body = sr.build_inline_comments(data, tier=2)[0]["body"]
        self.assertIn("<!-- pr-piet-tier:2 -->", body)
        self.assertIn("[backlog] Iets", body)

class TestMarkerAnchoring(unittest.TestCase):
    """Een geciteerde markering mag nooit als herkomst gelden.

    Regressie op #18, live gedemonstreerd: het model citeerde
    `<!-- pr-piet-tier:2 -->` letterlijk in zijn eigen bevinding, en de
    ongeankerde parser las die als herkomst -> verkeerde tier.
    """

    def _tier(self, body):
        data = _graphql([_thread("T", body=body)])
        return sr.normalise_threads(data)[0]["tier"]

    def test_quoted_marker_is_ignored(self):
        body = ("**[verified-bug] Tier parsing**\nHet model citeert "
                "<!-- pr-piet-tier:2 --> hier.\n\n<!-- pr-piet-tier:1 -->")
        self.assertEqual(self._tier(body), 1)

    def test_marker_not_at_the_end_is_ignored(self):
        body = "**[backlog] Iets**\n<!-- pr-piet-tier:2 -->\nmeer tekst"
        self.assertIsNone(self._tier(body))

    def test_marker_quoted_at_the_very_end_is_ignored(self):
        """Een citaat als laatste regel is geen herkomst (linker grens)."""
        body = "**[backlog] Iets**\nExpected footer: <!-- pr-piet-tier:2 -->"
        data = _graphql([_thread("T", body=body)])
        self.assertIsNone(sr.normalise_threads(data)[0]["tier"])

    def test_marker_on_its_own_line_is_read(self):
        body = "**[backlog] Iets**\ntekst\n  <!-- pr-piet-tier:2 -->  "
        data = _graphql([_thread("T", body=body)])
        self.assertEqual(sr.normalise_threads(data)[0]["tier"], 2)

    def test_marker_after_a_suggestion_fence_is_found(self):
        body = ("**[backlog] Iets**\n\n```suggestion\nx = 1\n```"
                "\n\n<!-- pr-piet-tier:2 -->")
        self.assertEqual(self._tier(body), 2)


class TestMarkerPlacement(unittest.TestCase):
    def test_marker_comes_after_the_suggestion_fence(self):
        """Anders zou de markering in de toe te passen patch belanden."""
        data = {"review": {"key_issues_to_review": [{
            "relevant_file": "a.py", "start_line": 1, "end_line": 2,
            "issue_header": "[backlog] Iets", "issue_content": "tekst",
            "suggested_fix": "x = 1"}]}}
        body = sr.build_inline_comments(data, tier=1)[0]["body"]
        self.assertLess(body.index("```"), body.index("<!-- pr-piet-tier:1 -->"))
        self.assertTrue(body.rstrip().endswith("<!-- pr-piet-tier:1 -->"))

class TestTimestampHandling(unittest.TestCase):
    def test_iso_variants_parse(self):
        a = sr._parse_ts("2026-12-08T13:00:00Z")
        b = sr._parse_ts("2026-12-08T13:00:00+00:00")
        c = sr._parse_ts("2026-12-08T13:00:00.500Z")
        self.assertEqual(a, b)
        self.assertLess(a, c)

    def test_unparseable_is_none(self):
        for value in ("", None, "gisteren", "2026-13-40T99:99:99Z"):
            with self.subTest(value=value):
                self.assertIsNone(sr._parse_ts(value))


class TestRunStartBoundary(unittest.TestCase):
    """Alleen threads van vóór de run-start mogen beoordeeld worden.

    Deze tests sturen de ECHTE resolve_superseded_threads aan met een
    gestubde _graphql. Een eerdere versie herdacht het filter in de test zelf,
    waardoor het verwijderen van de productieguard geen enkele test liet falen
    (bevinding op #18) -- dezelfde fout als twee rondes eerder.
    """

    def _run(self, created_at, run_start, active=(), thread_id="T1"):
        node = _thread(thread_id, body="**[backlog] Iets**")
        node["comments"]["nodes"][0]["createdAt"] = created_at
        resolved = []

        def fake(query, token, variables=None):
            if "resolveReviewThread" in query:
                resolved.append(variables["threadId"])
                return {}
            return _graphql([node])

        original = sr._graphql
        sr._graphql = fake
        self.addCleanup(setattr, sr, "_graphql", original)
        sr.resolve_superseded_threads(
            "m0nklabs/pr-piet", "18", "t", [{"id": i, "state": "active"} for i in active],
            "github-actions", self_tier=1, run_started_at=run_start,
        )
        return resolved

    def test_older_thread_is_closed(self):
        self.assertEqual(self._run("2026-12-08T12:00:00Z", "2026-12-08T13:00:00Z"), ["T1"])

    def test_thread_from_after_the_run_start_is_spared(self):
        self.assertEqual(self._run("2026-12-08T13:30:00Z", "2026-12-08T13:00:00Z"), [])

    def test_same_second_as_the_run_start_is_spared(self):
        self.assertEqual(self._run("2026-12-08T13:00:00Z", "2026-12-08T13:00:00Z"), [])

    def test_missing_timestamp_is_spared(self):
        self.assertEqual(self._run("", "2026-12-08T13:00:00Z"), [])

    def test_no_run_start_means_no_cleanup_at_all(self):
        """Fail-closed: zonder betrouwbare grens doen we niets."""
        self.assertEqual(self._run("2026-12-08T12:00:00Z", ""), [])

    def test_unreadable_run_start_means_no_cleanup(self):
        self.assertEqual(self._run("2026-12-08T12:00:00Z", "gisteren"), [])

    def test_offset_timestamps_are_compared_as_moments(self):
        # 15:10+02:00 is 13:10Z, dus NIEUWER dan de grens van 13:00Z
        self.assertEqual(self._run("2026-12-08T15:10:00+02:00",
                                   "2026-12-08T13:00:00Z"), [])
        # 12:00+02:00 is 10:00Z, dus ouder
        self.assertEqual(self._run("2026-12-08T12:00:00+02:00",
                                   "2026-12-08T13:00:00Z"), ["T1"])

    def test_a_present_finding_is_never_closed(self):
        self.assertEqual(
            self._run("2026-12-08T12:00:00Z", "2026-12-08T13:00:00Z",
                      active={"a.py::[backlog] Iets"}),
            [],
        )

class TestSummaryLine(unittest.TestCase):
    """De samenvattingsregel moet echt verschijnen, en kloppen.

    Regressie op #18: `closed` was niet geinitialiseerd, dus elke opruiming
    sloeg een uitzondering in en de samenvatting kwam nooit in de log. De
    suite bleef groen omdat alleen naar de mutaties werd gekeken.
    """

    def _run_capture(self, created_at, run_start, fail=False):
        import contextlib
        import io
        node = _thread("T1", body="**[backlog] Iets**")
        node["comments"]["nodes"][0]["createdAt"] = created_at
        sent = []

        def fake(query, token, variables=None):
            if "resolveReviewThread" in query:
                sent.append(variables["threadId"])
                if fail:
                    raise RuntimeError("mutation geweigerd")
                return {}
            return _graphql([node])

        original = sr._graphql
        sr._graphql = fake
        self.addCleanup(setattr, sr, "_graphql", original)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            sr.resolve_superseded_threads(
                "m0nklabs/pr-piet", "18", "t", [], "github-actions",
                self_tier=1, run_started_at=run_start)
        return sent, err.getvalue()

    def test_summary_is_printed_and_counts_the_close(self):
        sent, err = self._run_capture("2026-12-08T12:00:00Z", "2026-12-08T13:00:00Z")
        self.assertEqual(sent, ["T1"])
        self.assertIn("(threads: 1 van 1 opgeruimd, 0 eigen open, 0 open totaal", err)

    def test_summary_reports_zero_honestly(self):
        sent, err = self._run_capture("2026-12-08T13:30:00Z", "2026-12-08T13:00:00Z")
        self.assertEqual(sent, [])
        self.assertIn("(threads: 0 van 0 opgeruimd", err)

    def test_a_failed_mutation_is_not_counted_as_closed(self):
        sent, err = self._run_capture("2026-12-08T12:00:00Z", "2026-12-08T13:00:00Z",
                                      fail=True)
        self.assertEqual(sent, ["T1"], "de mutatie is wel geprobeerd")
        self.assertIn("(threads: 0 van 1 opgeruimd", err)
        self.assertIn("sluiten mislukte", err)

class TestHeadMoved(unittest.TestCase):
    """Een verschoven head maakt de bevindingenset ongeldig voor de opruiming.

    Regressie op #18 (`Stale head`): de review post op de head van vóór de
    modelcall, de opruiming kijkt daarna naar de levende threadlijst.
    """

    def test_same_head_may_clean(self):
        self.assertFalse(sr.head_moved("abc123", "abc123"))

    def test_moved_head_blocks(self):
        self.assertTrue(sr.head_moved("abc123", "def456"))

    def test_unknown_head_blocks(self):
        for reviewed, current in (("", "abc123"), ("abc123", ""), ("", "")):
            with self.subTest(reviewed=reviewed, current=current):
                self.assertTrue(sr.head_moved(reviewed, current),
                                "onbekend is fail-closed")


if __name__ == "__main__":
    unittest.main()
