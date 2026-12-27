"""Dismissing the bot's stale CHANGES_REQUESTED reviews.

GitHub keeps an undismissed CHANGES_REQUESTED review blocking a pull request
whatever later COMMENT reviews say, and the rulesets here do not dismiss reviews
on push. Measured on m0nklabs/oelala#292 (2026-12-27): five consecutive
non-blocking-only COMMENTED reviews on the current head, while an older
CHANGES_REQUESTED still pinned reviewDecision to CHANGES_REQUESTED and
mergeStateStatus to BLOCKED. A fresh PR-Piet review on the current head with no
blocking findings supersedes the bot's own earlier blocking reviews; they are
dismissed with a message naming the superseding review. Human reviews and a
review with blocking findings are out of scope.
"""

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import submit_review as sr  # noqa: E402

BOT = {"login": "github-actions[bot]", "type": "Bot"}
HUMAN = {"login": "m0nk111", "type": "User"}

POSTED = {"id": 300, "state": "COMMENTED", "user": BOT}


def _reviews():
    return [
        {"id": 50, "state": "APPROVED", "user": BOT},
        {"id": 90, "state": "CHANGES_REQUESTED", "user": HUMAN},
        {"id": 100, "state": "CHANGES_REQUESTED", "user": BOT},
        {"id": 200, "state": "COMMENTED", "user": BOT},
        {"id": 250, "state": "CHANGES_REQUESTED", "user": BOT},
        # newer than the posted review (another run between our POST and the
        # dismissal): must not be touched
        {"id": 350, "state": "CHANGES_REQUESTED", "user": BOT},
        POSTED,
    ]


def test_only_older_same_bot_changes_requested_reviews_are_dismissed():
    calls = []

    def fake_request(method, url, token, payload=None):
        calls.append((method, url, payload))
        if method == "GET":
            return _reviews()
        return {}

    with mock.patch.object(sr, "_request", side_effect=fake_request):
        dismissed = sr.dismiss_stale_changes_requested(
            "o/r", "292", "t", POSTED, "85394c40f9a20583b573b62ae6dd8d45d934ddea"
        )

    assert dismissed == 2
    puts = [c for c in calls if c[0] == "PUT"]
    assert len(puts) == 2
    urls = [u for _, u, _ in puts]
    assert any(u.endswith("/reviews/100/dismissals") for u in urls)
    assert any(u.endswith("/reviews/250/dismissals") for u in urls)
    assert not any("/reviews/50/" in u or "/reviews/90/" in u or "/reviews/200/" in u
                   or "/reviews/300/" in u or "/reviews/350/" in u for u in urls)
    for _, _, payload in puts:
        assert payload["event"] == "DISMISS"
        assert "Superseded by PR-Piet review 300" in payload["message"]
        assert "85394c40" in payload["message"]


def test_human_pat_posted_review_dismisses_nothing():
    human_posted = {"id": 300, "state": "COMMENTED", "user": HUMAN}
    with mock.patch.object(sr, "_request") as req:
        dismissed = sr.dismiss_stale_changes_requested(
            "o/r", "292", "t", human_posted, "85394c40"
        )
    assert dismissed == 0
    req.assert_not_called()


def test_failed_dismissal_is_not_fatal():
    def fake_request(method, url, token, payload=None):
        if method == "GET":
            return _reviews()
        raise RuntimeError("GitHub API 403 on dismissals: forbidden")

    with mock.patch.object(sr, "_request", side_effect=fake_request):
        assert sr.dismiss_stale_changes_requested("o/r", "292", "t", POSTED, "85394c40") == 0


def test_blocking_review_dismisses_nothing():
    with mock.patch.object(sr, "_request") as req:
        assert sr.maybe_dismiss_stale_blocks(
            "o/r", "292", "t", POSTED, "85394c40", "REQUEST_CHANGES"
        ) == 0
    req.assert_not_called()


def test_moved_head_dismisses_nothing():
    def fake_request(method, url, token, payload=None):
        if method == "GET":
            if "reviews" in url:
                return _reviews()
            return {"head": {"sha": "9999999999999999999999999999999999999999"}}
        return {}

    with mock.patch.object(sr, "_request", side_effect=fake_request):
        dismissed = sr.maybe_dismiss_stale_blocks(
            "o/r", "292", "t", POSTED, "85394c40", "COMMENT"
        )
    assert dismissed == 0


def test_non_blocking_review_dismisses_through_the_orchestrator():
    def fake_request(method, url, token, payload=None):
        if method == "GET":
            if "reviews" in url:
                return _reviews()
            return {"head": {"sha": "85394c40f9a20583b573b62ae6dd8d45d934ddea"}}
        return {}

    with mock.patch.object(sr, "_request", side_effect=fake_request):
        dismissed = sr.maybe_dismiss_stale_blocks(
            "o/r", "292", "t", POSTED, "85394c40f9a20583b573b62ae6dd8d45d934ddea", "COMMENT"
        )
    assert dismissed == 2
