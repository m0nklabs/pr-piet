#!/usr/bin/env python3
"""Tests for the per-head review lock in submit_review.py.

The design is docs/design-review-lock.md. Everything here is deterministic: no
network and no real waiting — the API is faked at the seams the module already
has (`_request`, `fetch_issue_comments`, `get_pr_head_sha`) and `time.sleep` is
recorded instead of slept.

Run: .venv/bin/python -m unittest tests.test_review_lock -v
"""

from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import submit_review  # noqa: E402

REPO = "m0nklabs/pr-piet-test"
TOKEN = "stub-token"
PR = "42"
HEAD = "b3f0c191" + "0" * 32
OTHER_HEAD = "d" * 40
RUN_A = "9001"
RUN_B = "9002"
RUN_DEAD = "8000"


def _iso(minutes_ago: float = 0.0) -> str:
    stamp = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _lock_comment(
    comment_id: int, run_id: str, head: str = HEAD, minutes_ago: float = 0.0
) -> dict:
    stamp = _iso(minutes_ago)
    marker = submit_review.review_lock_marker(head, run_id)
    # The marker's own `at` is stamped with "now" by review_lock_marker; rewrite
    # it so the fixture is consistent with created_at and either source ages it.
    body = marker.replace(
        marker.split(" at=", 1)[1], f"{stamp} -->"
    )
    return {"id": comment_id, "body": body, "created_at": stamp}


def _bot_review(
    head: str = HEAD,
    model: str = "z-ai/glm-5.3",
    minutes_ago: float = 1.0,
    review_id: int = 77,
    login: str = "pr-piet[bot]",
) -> dict:
    return {
        "id": review_id,
        "user": {"login": login, "type": "Bot" if login.endswith("[bot]") else "User"},
        "commit_id": head,
        "submitted_at": _iso(minutes_ago),
        "body": f"## PR-Piet review\n\nhead `{head[:8]}` · model `{model}`\n",
    }


class FakeGithub:
    """The lock's API calls against an in-memory comment list."""

    def __init__(self, comments=None, run_status=None, next_id=500,
                 rival_on_create=None):
        self.comments = list(comments or [])
        self.run_status = dict(run_status or {})
        self.next_id = next_id
        self.rival_on_create = rival_on_create
        self.created: list[int] = []
        self.deleted: list[int] = []
        self.calls: list[tuple[str, str]] = []

    def fetch_comments(self, repo, pr_number, token):
        return list(self.comments)

    def request(self, method, url, token, payload=None, *a, **kw):
        self.calls.append((method, url))
        if method == "GET" and "/actions/runs/" in url:
            run_id = url.rsplit("/", 1)[1]
            return {"id": run_id,
                    "status": self.run_status.get(run_id, "in_progress")}
        if method == "POST" and url.endswith(f"/issues/{PR}/comments"):
            # A rival lock that lands between my create and my re-list.
            if self.rival_on_create is not None:
                self.comments.append(self.rival_on_create)
                self.rival_on_create = None
            comment_id = self.next_id
            self.next_id += 1
            self.comments.append({
                "id": comment_id,
                "body": (payload or {}).get("body", ""),
                "created_at": _iso(),
            })
            self.created.append(comment_id)
            return {"id": comment_id}
        if method == "DELETE" and "/issues/comments/" in url:
            comment_id = int(url.rsplit("/", 1)[1])
            self.comments = [c for c in self.comments if c.get("id") != comment_id]
            self.deleted.append(comment_id)
            return {}
        raise AssertionError(f"unexpected API call: {method} {url}")


class LockTestCase(unittest.TestCase):
    def setUp(self):
        self.sleeps: list[float] = []

    @contextlib.contextmanager
    def api(self, github: FakeGithub):
        with mock.patch.object(
            submit_review, "fetch_issue_comments", github.fetch_comments
        ), mock.patch.object(
            submit_review, "_request", github.request
        ), mock.patch.object(
            submit_review.time, "sleep", self.sleeps.append
        ):
            yield github


class TestReviewLockMarker(LockTestCase):
    def test_marker_carries_head_run_and_time(self):
        marker = submit_review.review_lock_marker(HEAD, RUN_A)
        self.assertEqual(marker.split()[0], "<!--")
        self.assertEqual(marker.split()[1], "pr-piet-lock:v1")
        self.assertEqual(marker.split()[2], f"head={HEAD}")
        self.assertEqual(marker.split()[3], f"run={RUN_A}")
        self.assertEqual(marker.split()[5], "-->")
        self.assertRegex(marker.split()[4],
                         r"^at=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_marker_round_trips_through_lock_candidates(self):
        comment = {"id": 7, "body": submit_review.review_lock_marker(HEAD, RUN_A)}
        locks = submit_review.lock_candidates([comment], HEAD)
        self.assertEqual([(l["id"], l["head"], l["run"]) for l in locks],
                         [(7, HEAD, RUN_A)])


class TestLockCandidates(LockTestCase):
    def test_returns_them_lowest_id_first(self):
        comments = [
            _lock_comment(30, RUN_A),
            _lock_comment(10, RUN_B),
            _lock_comment(20, RUN_DEAD),
        ]
        self.assertEqual(
            [l["id"] for l in submit_review.lock_candidates(comments, HEAD)],
            [10, 20, 30],
        )

    def test_a_lock_for_another_head_is_not_a_candidate(self):
        comments = [_lock_comment(11, RUN_A, head=OTHER_HEAD)]
        self.assertEqual(submit_review.lock_candidates(comments, HEAD), [])

    def test_marker_quoted_in_a_code_fence_is_not_a_lock(self):
        quoted = (
            "## PR-Piet review\n\nA lock comment looks like this:\n\n"
            "```\n"
            f"<!-- pr-piet-lock:v1 head={HEAD} run=123 at=2026-12-14T10:00:00Z -->\n"
            "```\n"
        )
        comments = [{"id": 11, "body": quoted, "created_at": _iso()}]
        self.assertEqual(submit_review.lock_candidates(comments, HEAD), [])

    def test_marker_quoted_in_prose_is_not_a_lock(self):
        prose = (
            f"Expected footer: <!-- pr-piet-lock:v1 head={HEAD} run=123 "
            "at=2026-12-14T10:00:00Z --> is what a lock looks like."
        )
        comments = [{"id": 11, "body": prose, "created_at": _iso()}]
        self.assertEqual(submit_review.lock_candidates(comments, HEAD), [])

    def test_marker_with_a_trailing_line_is_not_a_lock(self):
        body = (
            submit_review.review_lock_marker(HEAD, RUN_A)
            + "\nthis comment carries more than the marker\n"
        )
        comments = [{"id": 11, "body": body, "created_at": _iso()}]
        self.assertEqual(submit_review.lock_candidates(comments, HEAD), [])

    def test_marker_without_a_run_is_not_a_lock(self):
        body = f"<!-- pr-piet-lock:v1 head={HEAD} run= at=2026-12-14T10:00:00Z -->"
        comments = [{"id": 11, "body": body, "created_at": _iso()}]
        self.assertEqual(submit_review.lock_candidates(comments, HEAD), [])

    def test_missing_or_empty_body_is_not_a_lock(self):
        comments = [{"id": 11}, {"id": 12, "body": ""}, {"id": 13, "body": None}]
        self.assertEqual(submit_review.lock_candidates(comments, HEAD), [])

    def test_a_review_body_is_not_a_lock(self):
        comments = [_bot_review()]
        self.assertEqual(submit_review.lock_candidates(comments, HEAD), [])


class TestRunIsLive(LockTestCase):
    def test_in_progress_and_queued_are_live(self):
        for status in ("in_progress", "queued"):
            github = FakeGithub(run_status={"1": status})
            with self.api(github):
                self.assertTrue(submit_review.run_is_live(REPO, "1", TOKEN), status)

    def test_completed_and_cancelled_are_dead(self):
        for status in ("completed", "cancelled"):
            github = FakeGithub(run_status={"1": status})
            with self.api(github):
                self.assertFalse(submit_review.run_is_live(REPO, "1", TOKEN), status)

    def test_an_unknown_status_counts_as_live(self):
        github = FakeGithub(run_status={"1": "waiting"})
        with self.api(github):
            self.assertTrue(submit_review.run_is_live(REPO, "1", TOKEN))

    def test_an_api_error_counts_as_live(self):
        """A lock may only be taken from a run that is provably dead."""
        with mock.patch.object(
            submit_review, "_request",
            side_effect=RuntimeError("GitHub API 503 op runs: unavailable"),
        ):
            self.assertTrue(submit_review.run_is_live(REPO, "1", TOKEN))

    def test_a_deleted_run_counts_as_live(self):
        with mock.patch.object(
            submit_review, "_request",
            side_effect=RuntimeError("GitHub API 404 op runs: Not Found"),
        ):
            self.assertTrue(submit_review.run_is_live(REPO, "1", TOKEN))

    def test_it_reads_the_run_endpoint(self):
        github = FakeGithub(run_status={"4242": "completed"})
        with self.api(github):
            submit_review.run_is_live(REPO, "4242", TOKEN)
        self.assertEqual(
            github.calls,
            [("GET", f"{submit_review.API}/repos/{REPO}/actions/runs/4242")],
        )


class TestMustPost(unittest.TestCase):
    """must_post is the dedupe rule of main(), without the API."""

    def test_no_review_means_post(self):
        self.assertTrue(submit_review.must_post([], HEAD, "m", 15.0))

    def test_same_model_inside_the_window_blocks(self):
        review = _bot_review(model="m", minutes_ago=2.0)
        self.assertFalse(submit_review.must_post([review], HEAD, "m", 15.0))

    def test_same_model_outside_the_window_posts(self):
        review = _bot_review(model="m", minutes_ago=20.0)
        self.assertTrue(submit_review.must_post([review], HEAD, "m", 15.0))

    def test_another_model_inside_the_window_posts(self):
        """A deliberate second opinion is not a duplicate."""
        review = _bot_review(model="other-model", minutes_ago=2.0)
        self.assertTrue(submit_review.must_post([review], HEAD, "m", 15.0))

    def test_a_zero_window_never_blocks(self):
        review = _bot_review(model="m", minutes_ago=0.0)
        self.assertTrue(submit_review.must_post([review], HEAD, "m", 0))

    def test_no_window_blocks_on_any_bot_review(self):
        """The fallback route has no window and no model filter."""
        review = _bot_review(model="a-completely-other-model", minutes_ago=600.0)
        self.assertFalse(submit_review.must_post([review], HEAD, "m", None))

    def test_no_window_still_ignores_a_human_review(self):
        review = _bot_review(minutes_ago=1.0, login="flip")
        self.assertTrue(submit_review.must_post([review], HEAD, "m", None))

    def test_a_review_on_another_head_does_not_count(self):
        review = _bot_review(head=OTHER_HEAD, model="m", minutes_ago=1.0)
        self.assertTrue(submit_review.must_post([review], HEAD, "m", 15.0))

    def test_an_unreadable_timestamp_does_not_block(self):
        review = _bot_review(model="m", minutes_ago=1.0)
        review["submitted_at"] = "not-a-timestamp"
        self.assertTrue(submit_review.must_post([review], HEAD, "m", 15.0))

    def test_the_body_marker_alone_identifies_the_head(self):
        review = _bot_review(model="m", minutes_ago=1.0)
        review["commit_id"] = OTHER_HEAD
        review["body"] += "\n<!-- pr-piet-review:v1 head=" + HEAD + " -->\n"
        self.assertFalse(submit_review.must_post([review], HEAD, "m", 15.0))


class TestAcquireReviewLock(LockTestCase):
    def test_a_free_head_gets_the_lock(self):
        github = FakeGithub()
        with self.api(github):
            lock_id = submit_review.acquire_review_lock(REPO, PR, HEAD, TOKEN, RUN_A)
        self.assertEqual(lock_id, github.created[0])
        self.assertEqual(github.deleted, [])
        self.assertEqual(
            submit_review.lock_candidates(github.comments, HEAD)[0]["run"], RUN_A
        )

    def test_a_higher_id_loses_and_its_lock_is_deleted(self):
        """Both runs created a lock; the lower id wins and the loser removes its own."""
        github = FakeGithub(rival_on_create=_lock_comment(120, RUN_B))
        with self.api(github):
            lock_id = submit_review.acquire_review_lock(REPO, PR, HEAD, TOKEN, RUN_A)
        self.assertIsNone(lock_id, "this run lost the tie-break")
        self.assertEqual(github.deleted, [500], "only this run's own lock is deleted")
        self.assertEqual([c["id"] for c in github.comments], [120],
                         "the winner's lock survives")

    def test_the_lowest_id_keeps_the_lock(self):
        github = FakeGithub(rival_on_create=_lock_comment(900, RUN_B))
        with self.api(github):
            lock_id = submit_review.acquire_review_lock(REPO, PR, HEAD, TOKEN, RUN_A)
        self.assertEqual(lock_id, 500)
        self.assertEqual(github.deleted, [])

    def test_a_cancelled_owner_does_not_block(self):
        stale = _lock_comment(100, RUN_DEAD, minutes_ago=1.0)
        github = FakeGithub([stale], run_status={RUN_DEAD: "cancelled"})
        with self.api(github):
            lock_id = submit_review.acquire_review_lock(REPO, PR, HEAD, TOKEN, RUN_A)
        self.assertEqual(lock_id, 500)
        self.assertEqual(github.deleted, [],
                         "a lock younger than the margin is left to the next run")

    def test_an_in_progress_owner_blocks(self):
        busy = _lock_comment(100, RUN_DEAD, minutes_ago=1.0)
        github = FakeGithub([busy], run_status={RUN_DEAD: "in_progress"})
        with self.api(github):
            lock_id = submit_review.acquire_review_lock(REPO, PR, HEAD, TOKEN, RUN_A)
        self.assertIsNone(lock_id)
        self.assertEqual(github.created, [])
        self.assertEqual(github.deleted, [])
        self.assertEqual(len(self.sleeps), submit_review.LOCK_ATTEMPTS - 1,
                         "the wait is bounded: LOCK_ATTEMPTS - 1 sleeps")
        self.assertEqual(set(self.sleeps), {submit_review.LOCK_WAIT_SECONDS})

    def test_a_dead_lock_past_the_margin_is_reaped(self):
        stale = _lock_comment(100, RUN_DEAD, minutes_ago=10.0)
        github = FakeGithub([stale], run_status={RUN_DEAD: "completed"})
        with self.api(github):
            lock_id = submit_review.acquire_review_lock(REPO, PR, HEAD, TOKEN, RUN_A)
        self.assertEqual(lock_id, 500)
        self.assertEqual(github.deleted, [100])

    def test_a_failing_reap_does_not_stop_the_acquisition(self):
        stale = _lock_comment(100, RUN_DEAD, minutes_ago=10.0)
        github = FakeGithub([stale], run_status={RUN_DEAD: "completed"})

        def request(method, url, token, payload=None, *a, **kw):
            if method == "DELETE":
                raise RuntimeError("GitHub API 403 op delete: forbidden")
            return github.request(method, url, token, payload)

        with mock.patch.object(
            submit_review, "fetch_issue_comments", github.fetch_comments
        ), mock.patch.object(
            submit_review, "_request", request
        ), mock.patch.object(
            submit_review.time, "sleep", self.sleeps.append
        ):
            lock_id = submit_review.acquire_review_lock(REPO, PR, HEAD, TOKEN, RUN_A)
        self.assertEqual(lock_id, 500)

    def test_a_refused_create_returns_no_lock(self):
        def request(method, url, token, payload=None, *a, **kw):
            raise RuntimeError("GitHub API 403 op create: forbidden")

        with mock.patch.object(
            submit_review, "fetch_issue_comments", lambda *a, **kw: []
        ), mock.patch.object(submit_review, "_request", request):
            self.assertIsNone(
                submit_review.acquire_review_lock(REPO, PR, HEAD, TOKEN, RUN_A)
            )

    def test_release_deletes_that_comment(self):
        github = FakeGithub([_lock_comment(100, RUN_A)])
        with self.api(github):
            submit_review.release_review_lock(REPO, TOKEN, 100)
        self.assertEqual(github.deleted, [100])
        self.assertEqual(github.calls[-1][1],
                         f"{submit_review.API}/repos/{REPO}/issues/comments/100")


class TestTheRace(LockTestCase):
    """The sequence the design review called the decisive test."""

    def test_the_second_owner_sees_the_first_review(self):
        github = FakeGithub()
        with self.api(github):
            lock_a = submit_review.acquire_review_lock(REPO, PR, HEAD, TOKEN, RUN_A)
            self.assertIsNotNone(lock_a)
            posted = [_bot_review(model="z-ai/glm-5.3", minutes_ago=0.0)]
            submit_review.release_review_lock(REPO, TOKEN, lock_a)
            lock_b = submit_review.acquire_review_lock(REPO, PR, HEAD, TOKEN, RUN_B)
            self.assertIsNotNone(lock_b)
            self.assertFalse(
                submit_review.must_post(posted, HEAD, "z-ai/glm-5.3", 15.0),
                "run B holds the lock and must see run A's review",
            )
            submit_review.release_review_lock(REPO, TOKEN, lock_b)
        self.assertEqual(github.comments, [], "both locks are released")

    def test_a_held_lock_keeps_the_second_owner_out(self):
        github = FakeGithub()
        with self.api(github):
            lock_a = submit_review.acquire_review_lock(REPO, PR, HEAD, TOKEN, RUN_A)
            self.assertIsNotNone(lock_a)
            lock_b = submit_review.acquire_review_lock(REPO, PR, HEAD, TOKEN, RUN_B)
            self.assertIsNone(lock_b, "the critical section admits one run")
            self.assertEqual(len(github.created), 1)
        self.assertEqual(len(self.sleeps), submit_review.LOCK_ATTEMPTS - 1)


REVIEW_JSON = (
    '{"review": {"key_issues_to_review": [{"issue_header": "[backlog] Note", '
    '"issue_content": "context", "relevant_file": "a.py", "start_line": 1, '
    '"end_line": 1}]}}'
)

CLEAN_REVIEW_JSON = '{"review": {"key_issues_to_review": []}}'


class FakeApi:
    """The review POST and the lock calls of one main() run."""

    def __init__(self, comment_id=4242):
        self.calls: list[tuple[str, str]] = []
        self.comment_id = comment_id

    def request(self, method, url, token, payload=None, *a, **kw):
        self.calls.append((method, url))
        if method == "POST" and url.endswith(f"/pulls/{PR}/reviews"):
            return {"id": 1, "html_url": "https://example.test/r/1"}
        if method == "POST" and url.endswith(f"/issues/{PR}/comments"):
            return {"id": self.comment_id}
        if method == "DELETE" and "/issues/comments/" in url:
            return {}
        raise AssertionError(f"unexpected API call: {method} {url}")

    def indexes(self, method, suffix=""):
        return [
            i for i, (verb, url) in enumerate(self.calls)
            if verb == method and url.endswith(suffix)
        ]


class TestMainWiring(LockTestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.review_json = Path(cls._tmp.name) / "review.json"
        cls.review_json.write_text(REVIEW_JSON, encoding="utf-8")
        cls.clean_review_json = Path(cls._tmp.name) / "clean.json"
        cls.clean_review_json.write_text(CLEAN_REVIEW_JSON, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run_main(self, extra_args, run_id=RUN_A, api=None, find_reviews=None,
                  find_reviews_side_effect=None, review_json=None):
        api = api or FakeApi()
        argv = [
            "submit_review.py",
            "--pr-number", PR,
            "--review-json", str(review_json or self.review_json),
            "--model", "z-ai/glm-5.3",
        ] + extra_args
        env = {
            "GITHUB_TOKEN": TOKEN,
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_RUN_ID": "" if run_id is None else run_id,
            "PR_PIET_SINGLE_CALL": "",
        }
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(submit_review, "_request", api.request), \
             mock.patch.object(submit_review, "fetch_issue_comments",
                               return_value=[]), \
             mock.patch.object(submit_review, "get_pr_head_sha",
                               return_value=HEAD), \
             mock.patch.object(submit_review, "get_added_lines_per_file",
                               return_value={}), \
             mock.patch.object(submit_review, "latest_findings_state",
                               return_value=[]), \
             mock.patch.object(submit_review, "find_reviews_for_head",
                               return_value=[] if find_reviews is None
                               else find_reviews,
                               side_effect=find_reviews_side_effect), \
             mock.patch.object(submit_review.time, "sleep", self.sleeps.append):
            return submit_review.main(), api

    def test_no_review_lock_skips_acquisition(self):
        with mock.patch.object(
            submit_review, "acquire_review_lock",
            side_effect=AssertionError("no lock may be acquired"),
        ) as acquire:
            rc, api = self._run_main(["--no-review-lock"])
        self.assertEqual(rc, 0)
        acquire.assert_not_called()
        self.assertEqual(api.indexes("DELETE"), [], "nothing to release")
        self.assertEqual(len(api.indexes("POST", f"/pulls/{PR}/reviews")), 1)

    def test_the_lock_is_acquired_by_default(self):
        with mock.patch.object(
            submit_review, "acquire_review_lock", return_value=4242
        ) as acquire:
            rc, api = self._run_main([])
        self.assertEqual(rc, 0)
        acquire.assert_called_once_with(REPO, PR, HEAD, TOKEN, RUN_A)
        self.assertEqual(api.indexes("DELETE"), [len(api.calls) - 1])

    def test_the_lock_is_released_after_the_review_is_posted(self):
        with mock.patch.object(
            submit_review, "acquire_review_lock", return_value=4242
        ):
            rc, api = self._run_main([])
        self.assertEqual(rc, 0)
        posted = api.indexes("POST", f"/pulls/{PR}/reviews")
        released = api.indexes("DELETE", "/issues/comments/4242")
        self.assertEqual(len(posted), 1)
        self.assertEqual(len(released), 1)
        self.assertLess(posted[0], released[0],
                        "the lock is released only after the review exists")

    def test_the_lock_is_released_when_the_post_fails(self):
        class FailingApi(FakeApi):
            def request(self, method, url, token, payload=None, *a, **kw):
                if method == "POST" and url.endswith(f"/pulls/{PR}/reviews"):
                    self.calls.append((method, url))
                    raise RuntimeError("GitHub API 422 op reviews: nope")
                return super().request(method, url, token, payload)

        api = FailingApi()
        with mock.patch.object(
            submit_review, "acquire_review_lock", return_value=4242
        ):
            rc, api = self._run_main([], api=api)
        self.assertEqual(rc, 1)
        self.assertEqual(api.indexes("DELETE", "/issues/comments/4242"),
                         [len(api.calls) - 1])

    def test_a_duplicate_under_the_lock_posts_nothing(self):
        duplicate = _bot_review(model="z-ai/glm-5.3", minutes_ago=0.5)
        with mock.patch.object(
            submit_review, "acquire_review_lock", return_value=4242
        ):
            rc, api = self._run_main([], find_reviews_side_effect=[[], [duplicate]])
        self.assertEqual(rc, 0)
        self.assertEqual(api.indexes("POST", f"/pulls/{PR}/reviews"), [],
                         "the duplicate suppresses the POST")
        self.assertEqual(api.indexes("DELETE", "/issues/comments/4242"),
                         [len(api.calls) - 1])

    def test_a_duplicate_records_the_existing_review_state(self):
        duplicate = _bot_review(model="z-ai/glm-5.3", minutes_ago=0.5)
        duplicate["body"] = (
            "## PR-Piet review — no findings\n\n"
            f"head `{HEAD[:8]}` · model `z-ai/glm-5.3`\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "dedupe-state"
            with mock.patch.object(
                submit_review, "acquire_review_lock", return_value=4242
            ):
                rc, api = self._run_main(
                    ["--dedupe-skipped-file", str(state_path)],
                    find_reviews_side_effect=[[], [duplicate]],
                )
            self.assertEqual(rc, 0)
            self.assertEqual(api.indexes("POST", f"/pulls/{PR}/reviews"), [],
                             "the duplicate suppresses the POST")
            self.assertEqual(state_path.read_text(encoding="utf-8"), "clean")

    def test_pre_lock_dedupe_also_records_the_existing_review_state(self):
        duplicate = _bot_review(model="z-ai/glm-5.3", minutes_ago=0.5)
        duplicate["body"] = (
            "## PR-Piet review — no findings\n\n"
            f"head `{HEAD[:8]}` · model `z-ai/glm-5.3`\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "dedupe-state"
            rc, api = self._run_main(
                ["--no-review-lock", "--dedupe-skipped-file", str(state_path)],
                find_reviews=[duplicate],
            )
            self.assertEqual(rc, 0)
            self.assertEqual(api.indexes("POST", f"/pulls/{PR}/reviews"), [],
                             "the pre-lock dedupe suppresses the POST")
            self.assertEqual(state_path.read_text(encoding="utf-8"), "clean")

    def test_a_failed_review_read_still_posts(self):
        with mock.patch.object(
            submit_review, "acquire_review_lock", return_value=4242
        ):
            rc, api = self._run_main(
                [], find_reviews_side_effect=RuntimeError(
                    "GitHub API 500 op reviews"
                )
            )
        self.assertEqual(rc, 0)
        self.assertEqual(len(api.indexes("POST", f"/pulls/{PR}/reviews")), 1,
                         "an unreadable review list may not cost the review")

    def test_no_run_id_skips_the_lock(self):
        with mock.patch.object(
            submit_review, "acquire_review_lock",
            side_effect=AssertionError("a lock without an owner run is refused"),
        ) as acquire:
            rc, api = self._run_main([], run_id=None)
        self.assertEqual(rc, 0)
        acquire.assert_not_called()
        self.assertEqual(len(api.indexes("POST", f"/pulls/{PR}/reviews")), 1)

    def test_the_lock_is_released_after_the_approve_fallback(self):
        """The APPROVE-to-COMMENT fallback is the second POST site: it is inside
        the same critical section, so the release comes after it too."""
        class RefusingApi(FakeApi):
            def __init__(self):
                super().__init__()
                self.posts = 0

            def request(self, method, url, token, payload=None, *a, **kw):
                if method == "POST" and url.endswith(f"/pulls/{PR}/reviews"):
                    self.posts += 1
                    self.calls.append((method, url))
                    if self.posts == 1:
                        raise RuntimeError(
                            'GitHub API 422: {"errors":["GitHub Actions is not '
                            'permitted to approve pull requests."]}'
                        )
                    return {"id": 2, "html_url": "https://example.test/r/2"}
                return super().request(method, url, token, payload)

        api = RefusingApi()
        with mock.patch.object(
            submit_review, "acquire_review_lock", return_value=4242
        ):
            rc, api = self._run_main(
                [], api=api, review_json=self.clean_review_json
            )
        self.assertEqual(rc, 0)
        self.assertEqual(len(api.indexes("POST", f"/pulls/{PR}/reviews")), 2,
                         "one refused APPROVE and one COMMENT fallback")
        self.assertEqual(api.indexes("DELETE", "/issues/comments/4242"),
                         [len(api.calls) - 1],
                         "the release happens after the fallback POST")


if __name__ == "__main__":
    unittest.main()


class TestOrphanedLock(unittest.TestCase):
    """A lock this run created must never survive a failure to claim it.

    The caller only releases a lock it was handed, so anything that fails
    between the create and the return has to remove the comment itself.
    """

    def test_a_listing_failure_after_the_create_removes_the_comment(self):
        github = FakeGithub([], next_id=700)
        created = {"id": 700}
        listings = {"n": 0}

        def fetch_comments(repo, pr_number, token):
            listings["n"] += 1
            if listings["n"] == 2:            # first list is fine, re-list is not
                raise RuntimeError("GitHub API 502 op list: bad gateway")
            return github.fetch_comments(repo, pr_number, token)

        with mock.patch.object(
            submit_review, "fetch_issue_comments", fetch_comments
        ), mock.patch.object(
            submit_review, "_request", github.request
        ), mock.patch.object(
            submit_review.time, "sleep", lambda *_: None
        ):
            with self.assertRaises(RuntimeError):
                submit_review.acquire_review_lock(REPO, PR, HEAD, TOKEN, RUN_A)

        self.assertIn(created["id"], github.deleted,
                      "the lock created before the failed listing must be removed")

    def test_a_stale_lock_with_an_unreadable_owner_does_not_block(self):
        """The age rule is the only path that retires a lock whose run cannot
        be read (the review job has no `actions: read`)."""
        stale = _lock_comment(120, RUN_DEAD,
                              minutes_ago=submit_review.LOCK_STALE_MINUTES + 5)
        github = FakeGithub([stale], run_status={RUN_DEAD: "in_progress"})

        def request(method, url, token, payload=None, *a, **kw):
            if method == "GET" and "/actions/runs/" in url:
                raise RuntimeError("GitHub API 403 op runs: forbidden")
            return github.request(method, url, token, payload)

        with mock.patch.object(
            submit_review, "fetch_issue_comments", github.fetch_comments
        ), mock.patch.object(
            submit_review, "_request", request
        ), mock.patch.object(
            submit_review.time, "sleep", lambda *_: None
        ):
            lock_id = submit_review.acquire_review_lock(REPO, PR, HEAD, TOKEN, RUN_A)

        self.assertIsNotNone(lock_id,
                             "an unreadable owner past the stale age must not block")
        self.assertIn(120, github.deleted, "the stale lock is reaped")
