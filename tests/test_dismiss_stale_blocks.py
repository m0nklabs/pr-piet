"""Dismissing the bot's stale CHANGES_REQUESTED reviews.

GitHub keeps an undismissed CHANGES_REQUESTED review blocking a pull request
whatever later COMMENT reviews say, and the rulesets here do not dismiss reviews
on push. Measured on m0nklabs/oelala#292 (2026-12-27): five consecutive
non-blocking-only COMMENTED reviews on the current head, while an older
CHANGES_REQUESTED still pinned reviewDecision to CHANGES_REQUESTED and
mergeStateStatus to BLOCKED. A fresh PR-Piet review on the current head with no
blocking findings supersedes the bot's own earlier blocking reviews; they are
dismissed with a message naming the superseding review.

Guards: only a full, fresh review dismisses (dismissal_allowed mirrors
cleanup_allowed: not incremental, state_ok, not --keep-threads), only the bot's
own reviews older than the new one, only blocks of its own tier (a second
opinion supersedes only tier-2 blocks; unmarked = tier 1), never a human
review, and never when the head moved.
"""

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import submit_review as sr  # noqa: E402

BOT = {"login": "github-actions[bot]", "type": "Bot"}
HUMAN = {"login": "m0nk111", "type": "User"}
HEAD = "85394c40f9a20583b573b62ae6dd8d45d934ddea"

POSTED = {"id": 300, "state": "COMMENTED", "user": BOT}


REVIEW_MARK = "<!-- pr-piet-review:v1 head=abcdef1234567890abcdef1234567890abcdef12 -->"


def _reviews():
    return [
        {"id": 50, "state": "APPROVED", "user": BOT, "body": REVIEW_MARK},
        {"id": 90, "state": "CHANGES_REQUESTED", "user": HUMAN, "body": REVIEW_MARK},
        {"id": 100, "state": "CHANGES_REQUESTED", "user": BOT, "body": REVIEW_MARK},
        {"id": 120, "state": "CHANGES_REQUESTED", "user": BOT, "body": REVIEW_MARK},
        # no comments at all; older PR-Piet review without a tier marker (tier 1)
        {"id": 130, "state": "CHANGES_REQUESTED", "user": BOT, "body": REVIEW_MARK},
        # another workflow in the repo posting under the same github-actions[bot]
        # login: not a PR-Piet review, never touched
        {"id": 140, "state": "CHANGES_REQUESTED", "user": BOT,
         "body": "## Some other workflow gate\n\nBlocked by the deploy check."},
        {"id": 200, "state": "COMMENTED", "user": BOT, "body": REVIEW_MARK},
        {"id": 250, "state": "CHANGES_REQUESTED", "user": BOT, "body": REVIEW_MARK},
        # newer than the posted review (another run between our POST and the
        # dismissal): must not be touched
        {"id": 350, "state": "CHANGES_REQUESTED", "user": BOT, "body": REVIEW_MARK},
        POSTED,
    ]


def _review_comments():
    return [
        {"pull_request_review_id": 100, "body": "x\n\n<!-- pr-piet-tier:1 -->"},
        {"pull_request_review_id": 120, "body": "x\n\n<!-- pr-piet-tier:2 -->"},
        {"pull_request_review_id": 250, "body": "y\n\n<!-- pr-piet-tier:1 -->"},
        # 130 has no inline comments (its findings were unresolvable): unmarked
        {"pull_request_review_id": 200, "body": "z\n\n<!-- pr-piet-tier:1 -->"},
    ]


def _fake_request(calls, head_sha=HEAD):
    def fake(method, url, token, payload=None):
        calls.append((method, url, payload))
        if method == "GET":
            if "/pulls/" in url and url.rstrip("/").endswith("292"):
                return {"head": {"sha": head_sha}}
            if "/reviews" in url:
                return _reviews()
            if "/comments" in url:
                return _review_comments()
            return {}
        return {}
    return fake


def test_only_older_same_bot_same_tier_reviews_are_dismissed():
    calls = []
    with mock.patch.object(sr, "_request", side_effect=_fake_request(calls)):
        dismissed = sr.dismiss_stale_changes_requested("o/r", "292", "t", POSTED, HEAD)

    # dismissed: 100 (tier 1), 130 (unmarked old PR-Piet review == tier 1),
    # 250 (tier 1). skipped: 120 (tier-2 block), 140 (other workflow: no
    # PR-Piet marker), 90 (human), 200 (commented), 350 (newer than ours),
    # 50 (approved).
    assert dismissed == 3
    puts = [c for c in calls if c[0] == "PUT"]
    urls = [u for _, u, _ in puts]
    assert sorted(u.rsplit("/reviews/", 1)[1].split("/")[0] for u in urls) == ["100", "130", "250"]
    assert not any("/reviews/120/" in u for u in urls)
    for _, _, payload in puts:
        assert payload["event"] == "DISMISS"
        assert "Superseded by PR-Piet review 300" in payload["message"]
        assert "85394c40" in payload["message"]


def test_tier_two_review_only_dismisses_tier_two_blocks():
    calls = []
    with mock.patch.object(sr, "_request", side_effect=_fake_request(calls)):
        dismissed = sr.dismiss_stale_changes_requested(
            "o/r", "292", "t", POSTED, HEAD, self_tier=2
        )
    assert dismissed == 1
    urls = [u for m, u, _ in calls if m == "PUT"]
    assert len(urls) == 1 and "/reviews/120/dismissals" in urls[0]


def test_human_pat_posted_review_dismisses_nothing():
    human_posted = {"id": 300, "state": "COMMENTED", "user": HUMAN}
    with mock.patch.object(sr, "_request") as req:
        dismissed = sr.dismiss_stale_changes_requested("o/r", "292", "t", human_posted, HEAD)
    assert dismissed == 0
    req.assert_not_called()


def test_failed_dismissal_is_not_fatal():
    calls = []

    def fake(method, url, token, payload=None):
        calls.append((method, url, payload))
        if method == "GET":
            if "/reviews" in url:
                return _reviews()
            if "/comments" in url:
                return _review_comments()
            return {"head": {"sha": HEAD}}
        raise RuntimeError("GitHub API 403 on dismissals: forbidden")

    with mock.patch.object(sr, "_request", side_effect=fake):
        assert sr.dismiss_stale_changes_requested("o/r", "292", "t", POSTED, HEAD) == 0
    puts = [u for m, u, _ in calls if m == "PUT"]
    # the three stale tier-1 blocks were actually attempted, and each failed
    assert len(puts) == 3, puts


def test_dismissal_gate_mirrors_the_thread_cleanup_gate():
    assert sr.dismissal_allowed(keep_threads=False,
                                state_ok=True, review_is_incremental=False) is True
    assert sr.dismissal_allowed(keep_threads=True,
                                state_ok=True, review_is_incremental=False) is False
    assert sr.dismissal_allowed(keep_threads=False,
                                state_ok=False, review_is_incremental=False) is False
    assert sr.dismissal_allowed(keep_threads=False,
                                state_ok=True, review_is_incremental=True) is False


def test_blocking_review_dismisses_nothing():
    with mock.patch.object(sr, "_request") as req:
        assert sr.maybe_dismiss_stale_blocks(
            "o/r", "292", "t", POSTED, HEAD, "REQUEST_CHANGES"
        ) == 0
    req.assert_not_called()


def test_empty_head_fails_closed():
    """An unknown head on either side counts as moved: no dismissal."""
    assert sr.head_moved("", HEAD) is True
    assert sr.head_moved(HEAD, "") is True
    assert sr.head_moved(HEAD, HEAD) is False


def test_moved_head_dismisses_nothing():
    calls = []
    calls_fake = _fake_request(calls, head_sha="9999999999999999999999999999999999999999")
    with mock.patch.object(sr, "_request", side_effect=calls_fake):
        dismissed = sr.maybe_dismiss_stale_blocks("o/r", "292", "t", POSTED, HEAD, "COMMENT")
    assert dismissed == 0
    assert not any(m == "PUT" for m, _, _ in calls)


def test_non_blocking_review_dismisses_through_the_orchestrator():
    calls = []
    with mock.patch.object(sr, "_request", side_effect=_fake_request(calls)):
        dismissed = sr.maybe_dismiss_stale_blocks("o/r", "292", "t", POSTED, HEAD, "COMMENT")
    assert dismissed == 3


def test_review_body_tier_marker_outranks_missing_inline_comments():
    """A tier-2 review with zero inline comments keeps its tier (pr-piet#34 review 2).

    The tier used to come only from the pr-piet-tier markers on inline comments;
    a tier-2 REQUEST_CHANGES whose locations were all unresolvable had no markers
    and was misattributed as tier 1, so a tier-1 review dismissed it.
    """
    reviews = [
        {"id": 100, "state": "CHANGES_REQUESTED", "user": BOT,
         "body": "## PR-Piet review — changes requested\n\n" + REVIEW_MARK
                 + "\n\n<!-- pr-piet-review-tier:2 -->"},
        {"id": 110, "state": "CHANGES_REQUESTED", "user": BOT,
         "body": "## PR-Piet review — changes requested\n\n" + REVIEW_MARK
                 + "\n\n<!-- pr-piet-review-tier:1 -->"},
        POSTED,
    ]

    def fake(method, url, token, payload=None):
        if method == "GET":
            if "/reviews" in url:
                return reviews
            if "/comments" in url:
                return []  # neither review has any inline comment
        return {}

    calls = []

    def recording(method, url, token, payload=None):
        calls.append((method, url))
        return fake(method, url, token, payload)

    with mock.patch.object(sr, "_request", side_effect=recording):
        dismissed_t1 = sr.dismiss_stale_changes_requested("o/r", "292", "t", POSTED, HEAD)
    puts_t1 = [u for m, u in calls if m == "PUT"]
    assert dismissed_t1 == 1
    assert len(puts_t1) == 1 and "/reviews/110/dismissals" in puts_t1[0]

    calls.clear()
    with mock.patch.object(sr, "_request", side_effect=recording):
        dismissed_t2 = sr.dismiss_stale_changes_requested(
            "o/r", "292", "t", POSTED, HEAD, self_tier=2
        )
    puts_t2 = [u for m, u in calls if m == "PUT"]
    assert dismissed_t2 == 1
    assert len(puts_t2) == 1 and "/reviews/100/dismissals" in puts_t2[0]


def test_review_body_tier_is_a_standalone_marker_and_the_last_one_wins():
    # a finding's text quoting the literal marker (not on its own line) must not count
    quoted = "The test data contains the literal <!-- pr-piet-review-tier:2 --> inline.\n"
    body = quoted + REVIEW_MARK + "\n\n<!-- pr-piet-review-tier:1 -->"
    assert sr.review_body_tier(body) == 1
    # a finding block quoting the marker on its OWN line before the real marker:
    # the appended (last) marker still wins, so a first-match regression fails here
    own_line_quote = (
        "A finding quotes:\n\n<!-- pr-piet-review-tier:2 -->\n\n"
        "as an example.\n\n" + REVIEW_MARK + "\n\n<!-- pr-piet-review-tier:1 -->"
    )
    assert sr.review_body_tier(own_line_quote) == 1
    assert sr.review_body_tier("no marker here") is None
    assert sr.review_body_tier("x <!-- pr-piet-review-tier:2 --> y") is None


def test_append_review_markers_puts_the_tier_in_the_body():
    for tier in (1, 2):
        body = sr.append_review_markers("## PR-Piet review\n", "abcdef1234567890", tier)
        assert body.endswith(sr._review_tier_marker(tier))
        assert sr._review_marker("abcdef1234567890") in body
        assert sr.review_body_tier(body) == tier
    # fallback body without a head still gets its tier
    assert sr.append_review_markers("## fallback", "", 2).endswith(
        sr._review_tier_marker(2)
    )
    assert sr.append_review_markers("", "abcdef1234567890", 1) == ""


def test_body_tier_reviews_skip_the_review_comments_fetch():
    """Comment fetch is a fallback only: body tier markers avoid the extra GETs."""
    reviews = [
        {"id": 100, "state": "CHANGES_REQUESTED", "user": BOT,
         "body": REVIEW_MARK + "\n\n<!-- pr-piet-review-tier:1 -->"},
        POSTED,
    ]
    calls = []

    def fake(method, url, token, payload=None):
        calls.append((method, url))
        if method == "GET":
            if "/reviews" in url:
                return reviews
            if "/comments" in url:
                raise AssertionError("comment fetch should not happen")
            if url.rstrip("/").endswith("292"):
                return {"head": {"sha": HEAD}}
        return {}

    with mock.patch.object(sr, "_request", side_effect=fake):
        dismissed = sr.maybe_dismiss_blocks_for_review(
            "o/r", "292", "t", POSTED, HEAD, "COMMENT",
            body="## full", had_fresh_body=True, incremental_flag=False,
            keep_threads=False, state_ok=True, self_tier=1,
        )
    assert dismissed == 1
    assert not any("/comments" in u for _, u in calls)


def test_glue_forwards_event_self_tier_and_incremental_flag():
    calls = []
    with mock.patch.object(sr, "_request", side_effect=_fake_request(calls)):
        assert sr.maybe_dismiss_blocks_for_review(
            "o/r", "292", "t", POSTED, HEAD, "COMMENT",
            body="## full", had_fresh_body=True, incremental_flag=True,
            keep_threads=False, state_ok=True, self_tier=1,
        ) == 0
    assert not any(m == "PUT" for m, _, _ in calls), "incremental run must not dismiss"

    calls.clear()
    with mock.patch.object(sr, "_request", side_effect=_fake_request(calls)):
        n = sr.maybe_dismiss_blocks_for_review(
            "o/r", "292", "t", POSTED, HEAD, "COMMENT",
            body="## full", had_fresh_body=True, incremental_flag=False,
            keep_threads=False, state_ok=True, self_tier=2,
        )
    puts = [u for m, u, _ in calls if m == "PUT"]
    assert n == 1 and len(puts) == 1 and "/reviews/120/dismissals" in puts[0]

    calls.clear()
    with mock.patch.object(sr, "_request", side_effect=_fake_request(calls)):
        assert sr.maybe_dismiss_blocks_for_review(
            "o/r", "292", "t", POSTED, HEAD, "REQUEST_CHANGES",
            body="## full", had_fresh_body=True, incremental_flag=False,
            keep_threads=False, state_ok=True, self_tier=1,
        ) == 0
    assert not any(m == "PUT" for m, _, _ in calls)


def test_review_body_tier_survives_the_findings_state_marker():
    """Step 4e appends the state marker with \\n\\n; the tier line still ends."""
    body = sr.append_review_markers("## PR-Piet review\n", HEAD, 2)
    body = body.rstrip() + "\n\n" + '<!-- pr-piet-findings:v1 {"findings":[]} -->'
    assert sr.review_body_tier(body) == 2


def test_failed_comment_fetch_still_dismisses_body_tier_candidates():
    """A comments error skips only the tier-less candidates, not the known ones."""
    reviews = [
        {"id": 100, "state": "CHANGES_REQUESTED", "user": BOT,
         "body": REVIEW_MARK + "\n\n<!-- pr-piet-review-tier:1 -->"},
        {"id": 130, "state": "CHANGES_REQUESTED", "user": BOT, "body": REVIEW_MARK},
        POSTED,
    ]
    calls = []

    def fake(method, url, token, payload=None):
        calls.append((method, url))
        if method == "GET":
            if "/reviews" in url:
                return reviews
            if "/comments" in url:
                raise RuntimeError("GitHub API 502 on comments: bad gateway")
        return {}

    with mock.patch.object(sr, "_request", side_effect=fake):
        dismissed = sr.dismiss_stale_changes_requested("o/r", "292", "t", POSTED, HEAD)
    puts = [u for m, u in calls if m == "PUT"]
    assert dismissed == 1
    assert len(puts) == 1 and "/reviews/100/dismissals" in puts[0]


def test_non_list_comment_response_still_dismisses_body_tier_candidates():
    reviews = [
        {"id": 100, "state": "CHANGES_REQUESTED", "user": BOT,
         "body": REVIEW_MARK + "\n\n<!-- pr-piet-review-tier:1 -->"},
        {"id": 130, "state": "CHANGES_REQUESTED", "user": BOT, "body": REVIEW_MARK},
        POSTED,
    ]
    calls = []

    def fake(method, url, token, payload=None):
        calls.append((method, url))
        if method == "GET":
            if "/reviews" in url:
                return reviews
            if "/comments" in url:
                return {"message": "unexpected"}  # not a list
        return {}

    with mock.patch.object(sr, "_request", side_effect=fake):
        dismissed = sr.dismiss_stale_changes_requested("o/r", "292", "t", POSTED, HEAD)
    puts = [u for m, u in calls if m == "PUT"]
    assert dismissed == 1
    assert len(puts) == 1 and "/reviews/100/dismissals" in puts[0]
