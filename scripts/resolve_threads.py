#!/usr/bin/env python3
"""Voert de thread-resolve-mutaties uit die de review-job heeft voorbereid.

De review-job draait met `contents: read` en kan `resolveReviewThread` niet
uitvoeren ("Resource not accessible by integration", oelala #256). Daarom
schrijft die job een plan (lijst thread-IDs) en draait deze job in een aparte
workflow-stap met `contents: write`. Dit script doet niets anders dan die
mutaties: geen model, geen PR-code, geen oordeel.

De selectie blijft dus in submit_review.py, waar alle poorten zitten; hier
staat alleen de uitvoering.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

GRAPHQL = "https://api.github.com/graphql"
RESOLVE = """
mutation($threadId: ID!) {
  resolveReviewThread(input: {threadId: $threadId}) {
    thread { id isResolved }
  }
}
"""


def resolve(thread_id: str, token: str) -> tuple[bool, str]:
    body = json.dumps({"query": RESOLVE, "variables": {"threadId": thread_id}})
    request = urllib.request.Request(
        GRAPHQL, data=body.encode("utf-8"),
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json",
                 "User-Agent": "pr-piet-resolve-threads"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        return False, f"HTTP {error.code}"
    except Exception as error:  # noqa: BLE001
        return False, str(error)
    if payload.get("errors"):
        return False, str(payload["errors"][0].get("message", "unknown"))
    thread = ((payload.get("data") or {}).get("resolveReviewThread") or {}).get("thread") or {}
    if thread.get("isResolved") is True:
        return True, "resolved"
    return False, f"isResolved={thread.get('isResolved')!r}"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ids-file", required=True,
                        help="JSON-lijst met thread-IDs (het plan)")
    parser.add_argument("--token", default="",
                        help="GitHub-token (default: GITHUB_TOKEN uit de omgeving)")
    args = parser.parse_args(argv[1:])

    import os
    token = args.token or os.environ.get("GITHUB_TOKEN", "")
    if not token:
        print("::error::geen GITHUB_TOKEN", file=sys.stderr)
        return 2
    try:
        ids = json.loads(open(args.ids_file, encoding="utf-8").read() or "[]")
    except (OSError, ValueError) as error:
        print(f"::error::plan onleesbaar: {error}", file=sys.stderr)
        return 2
    if not isinstance(ids, list):
        print("::error::plan is geen lijst", file=sys.stderr)
        return 2
    if not ids:
        print("(geen threads op te ruimen)")
        return 0

    failed = 0
    for thread_id in ids:
        ok, detail = resolve(str(thread_id), token)
        if ok:
            print(f"(thread gesloten: {thread_id})")
        else:
            failed += 1
            print(f"::warning::thread {thread_id} sluiten mislukte: {detail}",
                  file=sys.stderr)
    print(f"(threads: {len(ids) - failed} van {len(ids)} opgeruimd)")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
