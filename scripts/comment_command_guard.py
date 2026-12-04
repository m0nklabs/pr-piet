#!/usr/bin/env python3
"""Does this PR comment contain a pr-agent command?

The workflow triggers on **every** `issue_comment`, so this decides whether a
comment is a review request or just conversation. It must agree with pr-agent,
which ignores a comment that does not *begin* with a command
(`comment_body.lstrip().startswith("/")` in `github_action_runner.py`).

They disagreed until 2026-12-04: this guard scanned all lines while pr-agent
looks only at the start. A comment that merely *mentioned* `/review` on its last
line (oelala #256) therefore started a run that pr-agent ignored — and because
"the model produced nothing usable" is fatal (operator decision 2026-12-01), an
ordinary conversation comment turned the check red.

Usage:
    python3 comment_command_guard.py < body.txt      # prints true/false

Exit code is always 0; the caller reads the printed word.
"""

from __future__ import annotations

import re
import sys

# Matches pr-agent's own command surface as this stack uses it.
_COMMAND = re.compile(
    r"^[ \t]*/(?:review2?(?:[ \t]|=|$)|(?:improve|describe|ask|help|update_changelog"
    r"|add_docs|generate_labels|find_similar_component|feedback)(?:[ \t]|$))",
    re.IGNORECASE,
)


def first_content_line(body: str) -> str:
    """The first line that is not blank — where pr-agent expects the command.

    Leading blank lines are skipped because pr-agent `.lstrip()`s the body, so
    a comment that opens with a newline still has its command honoured.
    """
    for line in (body or "").splitlines():
        if line.strip():
            return line
    return ""


def has_command(body: str) -> bool:
    return bool(_COMMAND.match(first_content_line(body)))


def main() -> int:
    print("true" if has_command(sys.stdin.read()) else "false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
