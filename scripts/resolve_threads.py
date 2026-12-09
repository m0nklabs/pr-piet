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


def pr_head(repo: str, pr_number: str, token: str) -> str:
    url = f"https://api.github.com/repos/{repo}/pulls/{pr_number}"
    request = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {token}",
                      "Accept": "application/vnd.github+json",
                      "User-Agent": "pr-piet-resolve-threads"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return (json.loads(response.read().decode("utf-8")).get("head") or {}).get("sha", "")
    except Exception:  # noqa: BLE001
        return ""


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ids-file", required=True,
                        help="JSON-lijst met thread-IDs (het plan)")
    parser.add_argument("--repo", default="", help="owner/name (voor de head-controle)")
    parser.add_argument("--pr-number", default="", help="PR-nummer (voor de head-controle)")
    parser.add_argument("--token", default="",
                        help="GitHub-token (default: GITHUB_TOKEN uit de omgeving)")
    args = parser.parse_args(argv[1:])

    import os
    token = args.token or os.environ.get("GITHUB_TOKEN", "")
    if not token:
        print("::error::geen GITHUB_TOKEN", file=sys.stderr)
        return 2
    try:
        plan = json.loads(open(args.ids_file, encoding="utf-8").read() or "{}")
    except (OSError, ValueError) as error:
        print(f"::error::plan onleesbaar: {error}", file=sys.stderr)
        return 2
    if isinstance(plan, list):  # ouder plan zonder head: weigeren
        print("::error::plan heeft geen head; niets opgeruimd", file=sys.stderr)
        return 2
    ids = plan.get("ids") or []
    reviewed = plan.get("sha") or ""
    if not isinstance(ids, list):
        print("::error::plan.ids is geen lijst", file=sys.stderr)
        return 2
    # Is de head intussen verschoven? Dan hoort dit plan niet meer bij wat er nu
    # staat, en sluiten we niets (bevinding op #22).
    if args.repo and args.pr_number:
        current = pr_head(args.repo, args.pr_number, token)
        if not reviewed or not current or current != reviewed:
            print(f"(niets opgeruimd: head verschoof van "
                  f"{(reviewed or '?')[:8]} naar {(current or '?')[:8]})")
            return 0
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
