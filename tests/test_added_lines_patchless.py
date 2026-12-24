"""get_added_lines_per_file: an added file without a patch is still all '+' lines.

GitHub returns no `patch` (has_patch false) for very large diffs — measured on
m0nklabs/oelala#292 (a 6349-line added file) — yet the reviews API still
resolves inline comments on those lines (probe m0nklabs/pr-piet-test#53: line
100 via POST /pulls/53/comments and line 6000 via a review bundle both
accepted). Without this, such a file produced an empty added-line set, every
inline finding was skipped as unresolvable and no marker-bearing thread existed
for reply + resolve (a dismissed finding needs an inline thread).
"""

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import submit_review as sr  # noqa: E402


def test_patchless_added_file_counts_every_line():
    with mock.patch.object(sr, "_request", return_value=[
        {"filename": "scripts/huge.py", "status": "added", "additions": 6501, "has_patch": False},
        {"filename": "a.py", "status": "modified", "additions": 1,
         "patch": "@@ -1,2 +1,3 @@\n a\n+b\n c\n"},
    ]):
        added = sr.get_added_lines_per_file("o/r", "1", "t")
    # a range, not a materialized set: membership is O(1) and no 6501 ints exist
    assert added["scripts/huge.py"] == range(1, 6502)
    assert 6000 in added["scripts/huge.py"]
    assert added["a.py"] == {2}


def test_patchless_modified_file_stays_skipped():
    with mock.patch.object(sr, "_request", return_value=[
        {"filename": "big.py", "status": "modified", "additions": 5000, "changes": 9000},
    ]):
        added = sr.get_added_lines_per_file("o/r", "1", "t")
    assert added["big.py"] == set()


def test_patchless_added_file_comment_survives_the_filter():
    added = {"scripts/huge.py": range(1, 6502)}
    comments = [{"path": "scripts/huge.py", "line": 6000, "side": "RIGHT", "body": "x"}]
    kept, skipped = sr.filter_resolvable_comments(comments, added)
    assert skipped == 0
    assert kept == comments


def test_patchless_added_file_is_a_range_not_a_set():
    with mock.patch.object(sr, "_request", return_value=[
        {"filename": "big_generated.py", "status": "added", "additions": 500_000},
    ]):
        added = sr.get_added_lines_per_file("o/r", "1", "t")
    assert isinstance(added["big_generated.py"], range)
    assert 1 in added["big_generated.py"] and 500_000 in added["big_generated.py"]
