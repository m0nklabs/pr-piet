"""Verdict grading: only [verified-bug] may block a merge.

Operator decision 2026-11-02, following the Codex review rubric ("P0 only for
universal issues that do not depend on any assumptions"): an unverified or
unclassified finding must not block, because the reviewer cannot prove it.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from submit_review import approve_blocked_by, verdict_from_review  # noqa: E402


def _review(*issues):
    return {"review": {"key_issues_to_review": list(issues)}}


def _issue(header, content="A concrete trigger exists."):
    return {
        "relevant_file": "pkg/mod.py",
        "issue_header": header,
        "issue_content": content,
        "start_line": 1,
        "end_line": 2,
    }


def test_verified_bug_blocks():
    event, blocking, nonblocking, untagged = verdict_from_review(
        _review(_issue("[verified-bug] Null deref"))
    )
    assert event == "REQUEST_CHANGES"
    assert (blocking, nonblocking, untagged) == (1, 0, 0)


def test_hypothetical_does_not_block():
    event, blocking, nonblocking, untagged = verdict_from_review(
        _review(_issue("[hypothetical] Possible race"))
    )
    assert event == "COMMENT"
    assert (blocking, nonblocking, untagged) == (0, 1, 0)


def test_backlog_does_not_block():
    event, blocking, _, _ = verdict_from_review(_review(_issue("[backlog] Refactor")))
    assert event == "COMMENT"


def test_untagged_does_not_block_but_is_counted():
    """The old conservative default blocked on untagged findings; that is gone."""
    event, blocking, nonblocking, untagged = verdict_from_review(
        _review(_issue("Possible Bug"))
    )
    assert event == "COMMENT"
    assert blocking == 0
    assert nonblocking == 1
    assert untagged == 1


def test_verified_tag_with_uncertain_marker_does_not_block():
    """A low-confidence marker overrides the tag: it is not verified."""
    event, blocking, _, _ = verdict_from_review(
        _review(_issue("[verified-bug] Maybe broken", "UNCERTAIN: could not trace it"))
    )
    assert event == "COMMENT"
    assert blocking == 0


def test_mixed_findings_block_on_the_verified_one():
    event, blocking, nonblocking, untagged = verdict_from_review(
        _review(
            _issue("[hypothetical] Maybe"),
            _issue("[verified-bug] Real"),
            _issue("Unlabelled"),
        )
    )
    assert event == "REQUEST_CHANGES"
    assert (blocking, nonblocking, untagged) == (1, 2, 1)


def test_a_payload_without_a_findings_section_does_not_approve():
    """Garbage or truncated review JSON is unknown, not clean — approving it would approve a
    review that never happened, and clear a stale blocker while doing so."""
    for garbage in (
        {},
        {"review": None},
        {"review": {}},
        {"review": "text"},
        {"something": "else"},
    ):
        event, blocking, nonblocking, untagged = verdict_from_review(garbage)
        assert event == "COMMENT", garbage
        assert (blocking, nonblocking, untagged) == (0, 0, 0)


def test_no_findings_is_approve():
    """Operator decision 2026-11-29 (option A): a review with nothing in it approves.

    Without this the bot only ever posted COMMENT or REQUEST_CHANGES, and because the ruleset
    does not dismiss reviews on push, a REQUEST_CHANGES on an earlier commit blocked a pull
    request forever — even after every finding was fixed and the new head reviewed clean.
    Approving is not merging: the workflow never merges and the required approving-review count
    is zero.
    """
    event, blocking, nonblocking, untagged = verdict_from_review(_review())
    assert event == "APPROVE"
    assert (blocking, nonblocking, untagged) == (0, 0, 0)


def test_non_blocking_findings_still_comment():
    """Something to say is not the same as nothing to say: only a finding-free review approves."""
    for tag in ("[hypothetical]", "[backlog]"):
        event, blocking, _, _ = verdict_from_review(_review(_issue(f"{tag} Something")))
        assert event == "COMMENT", tag
        assert blocking == 0


def test_tag_matching_is_case_insensitive():
    event, blocking, _, _ = verdict_from_review(
        _review(_issue("[VERIFIED-BUG] Shouty"))
    )
    assert event == "REQUEST_CHANGES"
    assert blocking == 1


def test_approve_is_refused_when_a_blocking_finding_exists():
    """Defense-in-depth: an approval must never accompany a verified bug.

    The verdict function only returns APPROVE for a finding-free review, but `--event APPROVE`
    is still a CLI option, so the refusal lives in the guard rather than in the happy path.
    """
    event, blocking, _, _ = verdict_from_review(
        _review(_issue("[verified-bug] Broken"))
    )
    assert event == "REQUEST_CHANGES"
    assert blocking == 1


def test_the_approval_guard_blocks_a_verified_bug():
    """`--event APPROVE` is a CLI option; the guard is what stops it becoming a rubber stamp."""
    assert approve_blocked_by(_review(_issue("[verified-bug] Broken"))) == 1
    # Any finding vetoes an approval: APPROVE means "nothing in this review".
    assert approve_blocked_by(_review(_issue("[hypothetical] Maybe"))) == 1
    assert approve_blocked_by(_review(_issue("[backlog] Later"))) == 1
    assert approve_blocked_by(_review()) == 0
    # Unknown provenance is not "clean", and it is not "a finding" either: its own signal.
    assert approve_blocked_by(None) == -1
    assert approve_blocked_by({}) == -1
    assert approve_blocked_by({"review": None}) == -1


def _run_cli(tmp_path, review_json: dict, event: str):
    import json
    import os
    import subprocess

    payload = tmp_path / "review.json"
    payload.write_text(json.dumps(review_json))
    return subprocess.run(
        [
            "python3",
            str(Path(__file__).resolve().parents[1] / "scripts" / "submit_review.py"),
            "--pr-number", "1",
            "--review-json", str(payload),
            "--commit-sha", "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
            "--event", event,
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "GITHUB_REPOSITORY": "m0nklabs/x", "GITHUB_TOKEN": "fake"},
        timeout=120,
    )


def test_the_cli_refuses_an_approval_alongside_a_verified_bug(tmp_path):
    """`--event APPROVE` must not bypass the verdict, even when the caller insists.

    This drives the real entry point, so the guard inside `main()` is covered and not just the
    pure helper.
    """
    result = _run_cli(
        tmp_path,
        {"review": {"key_issues_to_review": [
            {"issue_header": "[verified-bug] Breaks on empty input", "issue_content": "trace"}
        ]}},
        "APPROVE",
    )
    assert result.returncode == 1
    assert "geweigerd: APPROVE" in result.stderr, result.stderr[-400:]


def test_the_cli_says_unknown_provenance_not_a_missing_finding(tmp_path):
    """An operator sent looking for a blocking finding that does not exist wastes their time."""
    result = _run_cli(tmp_path, {"something": "else"}, "APPROVE")
    assert "key_issues_to_review" in result.stderr, result.stderr[-400:]
    assert "bevinding(en) bevat" not in result.stderr, result.stderr[-400:]


def test_the_cli_does_not_refuse_a_clean_approval(tmp_path):
    """The same entry point must let a finding-free approval through to the submission call.

    The token is fake, so GitHub answers 401 — a deterministic outcome rather than a live
    dependency — and the assertion is that the *submission endpoint* was reached: a refusal, a
    crash before submission or an early return would all fail it.
    """
    result = _run_cli(tmp_path, {"review": {"key_issues_to_review": []}}, "APPROVE")
    assert "geweigerd" not in result.stderr, result.stderr[-400:]
    assert "pulls/1/reviews" in result.stderr, result.stderr[-400:]
