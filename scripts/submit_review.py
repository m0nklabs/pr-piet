#!/usr/bin/env python3
"""
submit_review.py — PR-Piet converter: pr-agent review + /improve -> formele GitHub review.

Zet de pr-agent output om naar een formele pull-request review via de
GitHub REST API (POST /repos/{owner}/{repo}/pulls/{pull_number}/reviews),
zodat de PR eruitziet zoals een Copilot-review:

  - state-badge: REQUEST_CHANGES (key issues) of COMMENT (schoon)
  - inline comment-threads op de diff (path/line/side/body)
  - de samenvattende markdown als review-body
  - /improve code-suggesties: de ```diff```-blokken worden omgezet naar
    ```suggestion```-fences, zodat GitHub een "Apply"-knop toont (zoals
    Copilot-suggesties)

Bronnen (gecombineerd in één formele review):
  1. --review-json <bestand>: JSON zoals pr-agent die naar GITHUB_OUTPUT
     schrijft (github_action_config.enable_output=true) -> {"review": {...}}
     (key-issues -> inline comments[])
  2. de nieuwste issue-comment met een gegeven heading (--heading) ->
     review-body ("PR Reviewer Guide"-markdown)
  3. de nieuwste issue-comment met --suggestions-heading (default
     "PR Code Suggestions") -> /improve suggesties -> ```suggestion```-fences

Gebruik (in de review-job):
  GITHUB_TOKEN / GITHUB_REPOSITORY zijn env-verplicht.
  python3 submit_review.py \
    --pr-number <n> \
    [--review-json <file>] \
    [--heading "PR Reviewer Guide"] \
    [--since <iso-timestamp>] \
    [--suggestions-heading "PR Code Suggestions"] \
    [--event auto|COMMENT|REQUEST_CHANGES|APPROVE] \
    [--commit-sha <sha>] \
    [--no-body]

Uitvoer op stdout:
  review-URL (https://github.com/.../pull/N#pullrequestreview-<id>) of
  "(geen review geplaatst)" met reden.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request

API = "https://api.github.com"


# ---------------------------------------------------------------------------
# GitHub API helpers
# ---------------------------------------------------------------------------

def _request(method: str, url: str, token: str, payload: dict | None = None) -> dict:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "pr-piet",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:400]
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"GitHub API {exc.code} op {url}: {detail}") from exc
    # A successful DELETE answers 204 with no body; json.load() raised on it,
    # which made a completed delete look like a failed one.
    return json.loads(raw) if raw else {}


GRAPHQL = f"{API}/graphql"

# Een inline-comment van deze reviewer begint met de bevindingskop in bold, bv.
# "**[verified-bug] Cap bypass**". Daarmee reconstrueer je dezelfde identiteit
# als in de finding-state ("path::header") en kun je zien of die bevinding in
# deze ronde nog bestaat.
# Herkomstmarkering in een inline comment (onzichtbaar in de gerenderde review).
# Links én rechts geankerd: de markering telt alleen als hij op een eigen regel
# staat en de body ermee eindigt. Zonder de linker grens las een body die
# eindigde met "Expected footer: <!-- pr-piet-tier:2 -->" als tier 2
# (bevinding op #18).
_THREAD_TIER = re.compile(r"(?:\A|\n)[ \t]*<!--\s*pr-piet-tier:(?P<tier>[12])\s*-->[ \t]*\Z")

# De drie classificaties die de prompt elke key-issue laat beginnen.
_FINDING_TAGS = ("[verified-bug]", "[hypothetical]", "[backlog]")


def _thread_header(body: str) -> str:
    """De bevindingskop uit de eerste regel van een inline comment.

    Alleen als die regel volledig omvat wordt door `**`: begint én eindigt met
    `**`. Bewust geen regex die op de eerste `*` stopt — dan werd
    "**[verified-bug] Reject **kwargs**" afgekapt tot "[verified-bug] Reject",
    kreeg de thread een andere identiteit dan de state en sloot de opruiming een
    thread waarvan de bevinding nog bestond (blocking bevinding op #18).
    """
    text = (body or "").strip()
    if not text:
        return ""
    first = text.splitlines()[0].strip()
    if len(first) <= 4 or not first.startswith("**") or not first.endswith("**"):
        return ""
    header = first[2:-2].strip()
    # Alleen een echte bevindingskop telt. Zonder deze allowlist zou een
    # vetgedrukte kop van een ander soort thread ("**Suggestion:**", zie
    # build_suggestion_comments) als bevinding gelden, nooit in de actieve set
    # staan en dus gesloten worden (blocking bevinding op #18).
    return header if header.startswith(_FINDING_TAGS) else ""


_OPEN_THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          isResolved
          path
          comments(first: 1) { nodes { author { login __typename } body createdAt } }
        }
      }
    }
  }
}
"""

_RESOLVE_THREAD = """
mutation($threadId: ID!) {
  resolveReviewThread(input: {threadId: $threadId}) { thread { isResolved } }
}
"""


def _graphql(query: str, token: str, variables: dict | None = None) -> dict:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "pr-piet",
        "Content-Type": "application/json",
    }
    data = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")
    req = urllib.request.Request(GRAPHQL, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.load(resp)
    if payload.get("errors"):
        raise RuntimeError(f"GitHub GraphQL: {payload['errors'][:2]}")
    return payload.get("data") or {}


def normalise_threads(data: dict) -> list[dict]:
    """GraphQL-antwoord -> lijst met wat we nodig hebben (testbaar zonder net)."""
    threads = (((data.get("repository") or {}).get("pullRequest") or {})
               .get("reviewThreads") or {}).get("nodes") or []
    out = []
    for thread in threads:
        comments = (thread.get("comments") or {}).get("nodes") or []
        first = comments[0] if comments else {}
        body = (first.get("body") or "").strip()
        author_obj = first.get("author") or {}
        author = author_obj.get("login") or ""
        # __typename onderscheidt een app-bot van een mens met dezelfde login.
        # Alleen op de [bot]-suffix afgaan is niet genoeg: `mergify` bestaat als
        # gebruikersnaam én als app-slug (bevinding op #18).
        is_bot = (author_obj.get("__typename") or "") == "Bot"
        tier_match = _THREAD_TIER.search(body)
        tier = int(tier_match.group(1)) if tier_match else None
        header = _thread_header(body)
        out.append({
            "id": thread.get("id") or "",
            "resolved": bool(thread.get("isResolved")),
            # isOutdated wordt niet meer gebruikt als grond; bewust niet bewaard.
            "path": thread.get("path") or "",
            "author": author,
            "is_bot": is_bot,
            "tier": tier,
            "created_at": first.get("createdAt") or "",
            # Zelfde identiteit als de finding-state: _finding_key hasht te
            # lange keys, dus een rauwe f-string zou daar nooit op matchen.
            "finding_id": _finding_key(
                {"relevant_file": thread.get("path") or "", "issue_header": header}
            ) if header else "",
        })
    return out


def _login_core(login: str) -> str:
    """Vergelijkbare vorm van een actor-login: zonder de `[bot]`-suffix.

    REST noemt dezelfde actor `github-actions[bot]`, GraphQL `github-actions`.
    Zonder deze normalisatie matcht de vergelijking nooit en doet de hele
    opruiming niets (bevinding op #18; mijn eerste tests gebruikten aan beide
    kanten dezelfde spelling en verborgen dat).
    """
    return (login or "").strip().removesuffix("[bot]")


def threads_to_resolve(
    threads: list[dict], active_ids: set[str], self_login: str,
    self_tier: int = 1,
) -> list[str]:
    """Welke van ONZE open threads deze ronde achterhaald zijn.

    Alleen threads met een herkenbare bevindingskop komen in aanmerking: zonder
    kop weten we niet welke bevinding erbij hoort, dus blijft hij open. Twee
    grond: de bevinding komt in deze ronde niet meer voor (id niet in
    active_ids).

    Nooit een thread van iemand anders en nooit iets dat al dicht is.
    """
    doomed: list[str] = []
    me = _login_core(self_login)
    if not me:
        return doomed
    for thread in threads:
        if thread.get("resolved") or not thread.get("id"):
            continue
        if not thread.get("is_bot"):
            continue  # een mens met dezelfde login is niet ons
        if _login_core(thread.get("author")) != me:
            continue
        # Een thread van een andere tier heeft een andere bevindingenset; die
        # beoordelen we niet. Ongemarkeerde threads zijn van vóór deze fix en
        # tellen als tier 1 (de enige tier die ooit automatisch liep).
        thread_tier = thread.get("tier")
        if thread_tier is not None and thread_tier != self_tier:
            continue
        if thread_tier is None and self_tier != 1:
            continue
        finding_id = thread.get("finding_id") or ""
        if not finding_id:
            continue  # geen kop: niet aanraken
        # Eén grond, bewust: de bevinding komt in deze ronde niet meer voor.
        # "outdated" alleen is géén grond — de regel kan verschoven zijn terwijl
        # de bevinding nog bestaat, en als de vervangende inline comment door
        # de resolvable-filter valt, staat die bevinding nergens meer als thread
        # (bevinding op #18).
        if finding_id not in active_ids:
            doomed.append(thread["id"])
    return doomed


def review_is_incremental(body: str, had_fresh_body: bool, flag: bool = False) -> bool:
    """Dekt deze review alleen de delta?

    De workflow zegt het expliciet (`--incremental`) wanneer hij zelf een
    push-trigger of `/review -i` doorgeeft; dat is het enige betrouwbare
    signaal. Marker-detectie in de body blijft als tweede bron werken, maar
    `not had_fresh_body` is eruit: deze stack zet `publish_output: "false"`,
    dus pr-agent post nooit een verse guide-comment en die voorwaarde was
    daardoor ALTIJD waar — de opruiming sloeg zichzelf org-breed af
    (bevinding 2026-12-08 op oelala #256).

    Alleen een lege body zonder vlag en zonder verse comment geldt als
    incrementeel. Let op: de workflow-vlag is in deze stack het enige
    betrouwbare signaal -- er is geen verse guide-comment om markers in te
    vinden (publish_output=false).
    """
    if flag:
        return True
    text = body or ""
    if "pr-agent:review:incremental" in text or "Incremental PR Reviewer Guide" in text:
        return True
    return not text.strip() and not had_fresh_body


def _parse_ts(value: str):
    """ISO-8601 -> datetime (UTC), of None als het niet te lezen is.

    Lexicografisch vergelijken werkt alleen zolang beide kanten exact
    dezelfde vorm hebben; één `+00:00` of een fractie erbij en de uitkomst
    klopt niet meer. Bij twijfel None -> fail-closed.
    """
    text = (value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def head_moved(reviewed_sha: str, current_sha: str) -> bool:
    """Is de head verschoven sinds de analyse?

    De review post op de head van vóór de modelcall; de opruiming kijkt daarna
    naar de levende threadlijst. Ligt er een push tussen, dan beoordelen we
    threads van nieuwer werk met een oude bevindingenset (#18). Onbekend telt
    als "verschoven": dan ruimen we niet op.
    """
    if not reviewed_sha or not current_sha:
        return True
    return reviewed_sha != current_sha


def posted_by_bot(posted: dict | None) -> bool:
    """Is de review die we net postten door een BOT gedaan?

    Een menselijke PAT met een login die op een app-slug lijkt mag nooit
    dezelfde opruimrechten krijgen (reviewer-collision, #18). Ontbrekend of
    null type telt als "nee": fail-closed.
    """
    return (((posted or {}).get("user") or {}).get("type") or "") == "Bot"


def is_second_opinion(heading: str) -> bool:
    """Draait deze aanroep de tier-2 second opinion?

    Een second opinion heeft zijn eigen bevindingenset en dekt niet per se wat
    tier 1 zag. Zou die opruimen, dan sloot hij tier-1-threads waarvan de
    bevinding alleen in die andere set voorkomt (#18).
    """
    return "tier 2" in (heading or "").lower()


def cleanup_allowed(
    *, keep_threads: bool, state_ok: bool, review_is_incremental: bool,
) -> bool:
    """Mag deze run threads opruimen?

    Drie uitsluitingen, elk met een reden:
    - --keep-threads: de operator wil het niet;
    - de finding-state is niet (volledig) opgebouwd: dan is "niet gevonden"
      geen bewijs van "opgelost" en zouden we alles sluiten;
    - een INCREMENTELE review dekt alleen de delta; bevindingen buiten de delta
      zijn niet opnieuw bekeken en mogen dus niet als verdwenen gelden;
    - een SECOND OPINION mag alleen zijn EIGEN threads beoordelen; dat is een
      herkomstvraag (de tier-markering), geen vraag aan deze poort.
    """
    if keep_threads or not state_ok or review_is_incremental:
        return False
    return True


def dismissal_allowed(
    *, keep_threads: bool, state_ok: bool, review_is_incremental: bool,
) -> bool:
    """May this review dismiss the bot's own earlier CHANGES_REQUESTED reviews?

    Mirrors cleanup_allowed for threads:
    - an INCREMENTAL (delta-only) review did not look at the rest of the diff;
    - a fallback body (state_ok false) is not a fresh review;
    - --keep-threads asks to leave the earlier state alone.
    A second opinion (tier 2) is not excluded here: it can post REQUEST_CHANGES
    itself (verdict_from_review is the same for both tiers, and /review2 runs
    tier 2 alone), so it must also be able to supersede its own tier's block.
    Which blocks a review may clear is decided per review by the tier filter in
    dismiss_stale_changes_requested() (self_tier == the posted review's tier).
    """
    return cleanup_allowed(
        keep_threads=keep_threads, state_ok=state_ok,
        review_is_incremental=review_is_incremental,
    )


def _fetch_open_threads(repo: str, pr_number: str, token: str) -> list[dict]:
    owner, _, name = repo.partition("/")
    data = _graphql(_OPEN_THREADS_QUERY, token,
                    {"owner": owner, "name": name, "number": int(pr_number)})
    threads = normalise_threads(data)
    page = (((data.get("repository") or {}).get("pullRequest") or {})
            .get("reviewThreads") or {}).get("pageInfo") or {}
    seen_cursors: set[str] = set()
    pages = 1
    while page.get("hasNextPage"):
        cursor = page.get("endCursor") or ""
        # Zonder deze twee remmen zou een API die hasNextPage blijft zeggen
        # met een gelijke cursor eindeloos doorlopen (bevinding op #18).
        if not cursor or cursor in seen_cursors or pages >= 20:
            print("::warning::thread-paginering afgebroken (cursor/paginacap)",
                  file=sys.stderr)
            break
        seen_cursors.add(cursor)
        pages += 1
        data = _graphql(_OPEN_THREADS_QUERY, token,
                        {"owner": owner, "name": name, "number": int(pr_number),
                         "after": cursor})
        threads.extend(normalise_threads(data))
        page = (((data.get("repository") or {}).get("pullRequest") or {})
                .get("reviewThreads") or {}).get("pageInfo") or {}
    return threads


def resolve_superseded_threads(
    repo: str, pr_number: str, token: str, state: list[dict], self_login: str,
    self_tier: int = 1, run_started_at: str = "", plan_out: str = "",
    reviewed_sha: str = "",
) -> None:
    """Sluit de threads die deze run achterhaald heeft. Faalt nooit hard.

    Zonder dit blijft een goedgekeurde PR geblokkeerd door threads van een
    eerdere ronde (repo's met required_review_thread_resolution; oelala #256
    was APPROVED en tóch niet mergebaar).
    """
    if not self_login or not repo.partition("/")[0] or not repo.partition("/")[2]:
        print("(threads niet opgeruimd: geen login of ongeldige repo-naam)",
              file=sys.stderr)
        return
    try:
        threads = _fetch_open_threads(repo, pr_number, token)
        active_ids = {e.get("id") for e in state if e.get("state") == "active"}
        doomed = threads_to_resolve(threads, active_ids, self_login, self_tier)
        # Alleen threads die al bestonden TOEN DEZE RUN BEGON, mogen beoordeeld
        # worden. Dat dicht twee gaten in één regel: een parallelle run kan zijn
        # verse thread niet kwijtraken, en een run waarvan de analyse op een
        # oudere head rust sluit geen threads van nieuwer werk (#18).
        cutoff = _parse_ts(run_started_at)
        if cutoff is None:
            print("(threads niet opgeruimd: run-starttijd onleesbaar)",
                  file=sys.stderr)
            return
        recent = {
            t["id"] for t in threads
            if (_parse_ts(t.get("created_at"))
                or datetime.max.replace(tzinfo=timezone.utc)) >= cutoff
        }
        doomed = [t for t in doomed if t not in recent]

        # De workflow geeft `contents: read` aan deze job, en de
        # resolve-mutatie vereist `contents: write`. Daarom schrijft deze job
        # alleen een PLAN; een aparte job met de minimale extra permissie voert
        # de mutaties uit (operator-besluit 2026-12-09).
        if plan_out:
            # De head meeschrijven: de uitvoerende job is een aparte run-stap en
            # moet zelf kunnen zien of het plan nog bij de huidige head hoort
            # (bevinding op #22: head_moved beschermde alleen het MAKEN).
            Path(plan_out).write_text(
                json.dumps({"sha": reviewed_sha, "ids": doomed}), encoding="utf-8")
            print(f"(threads: plan van {len(doomed)} geschreven naar {plan_out})",
                  file=sys.stderr)
            return

        closed = 0
        for thread_id in doomed:
            try:
                _graphql(_RESOLVE_THREAD, token, {"threadId": thread_id})
                closed += 1
                print(f"(thread gesloten: {thread_id})", file=sys.stderr)
            except Exception as error:  # noqa: BLE001
                print(f"::warning::thread {thread_id} sluiten mislukte: {error}",
                      file=sys.stderr)
        open_count = sum(1 for t in threads if not t.get("resolved"))
        ours = sum(1 for t in threads if not t.get("resolved") and t.get("is_bot")
                   and _login_core(t.get("author")) == _login_core(self_login))
        # Altijd loggen, ook bij 0: een opruiming die niets doet hoort zichtbaar
        # te zijn. De vorige ronde verborg een complete no-op achter stilte.
        # De tellingen komen uit de momentopname van vóór het sluiten; zonder
        # deze correctie meldt de regel "1 opgeruimd, 1 eigen open" voor
        # dezelfde thread (bevinding op #18).
        print(f"(threads: {closed} van {len(doomed)} opgeruimd, "
              f"{max(0, ours - closed)} eigen open, "
              f"{max(0, open_count - closed)} open totaal)", file=sys.stderr)
    except Exception as error:  # noqa: BLE001 - opruimen mag de review nooit kosten
        print(f"::warning::threads opruimen mislukte: {error}", file=sys.stderr)


def fetch_issue_comments(repo: str, pr_number: str, token: str) -> list:
    comments: list = []
    page = 1
    while True:
        url = f"{API}/repos/{repo}/issues/{pr_number}/comments?per_page=100&page={page}"
        batch = _request("GET", url, token)
        comments.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return comments


def get_pr_head_sha(repo: str, pr_number: str, token: str) -> str:
    pr = _request("GET", f"{API}/repos/{repo}/pulls/{pr_number}", token)
    return (pr.get("head") or {}).get("sha", "")


# ---------------------------------------------------------------------------
# Dedup: per head-SHA maximaal één formele review (review_marker volgens
# reusable-github-pr-review-loop.md: <!-- generic-pr-review:v1 key=... head=... -->)
# ---------------------------------------------------------------------------

def _review_marker(commit_sha: str) -> str:
    return f"<!-- pr-piet-review:v1 head={commit_sha} -->"


# Standalone line only, and the LAST match wins: a finding's text can quote the
# literal marker (this repo's own tests do) and that quoted copy must not be
# read as this review's tier.
_REVIEW_TIER = re.compile(
    r"(?:\A|\n)[ \t]*<!--\s*pr-piet-review-tier:(?P<tier>[12])\s*-->[ \t]*(?=\n|\Z)"
)
# A PR-Piet review carries its own head marker since 2026-08-26; the workflow
# token's login (github-actions[bot]) is shared with every other workflow in the
# repo, so the markup, not the login, is the identity that counts.
_PR_PIET_REVIEW_MARKER = re.compile(
    r"<!--\s*pr-piet-review:v1 head=[0-9a-f]{7,40}\s*-->"
)


def review_body_tier(body: str) -> int | None:
    """Tier from a review body's own standalone pr-piet-review-tier marker."""
    tiers = [int(m.group("tier")) for m in _REVIEW_TIER.finditer(body or "")]
    return tiers[-1] if tiers else None


def append_review_markers(body: str, commit_sha: str, tier: int) -> str:
    """Append the review marker and the review-tier marker to a review body.

    Step 4d: the head marker lets a later run recognise the review, the tier
    marker lets a later run tell whether a CHANGES_REQUESTED block belongs to
    tier 1 or the tier-2 second opinion even when the review has no inline
    comments.
    """
    if not body:
        return body
    if commit_sha:
        body = body.rstrip() + "\n\n" + _review_marker(commit_sha)
    return body.rstrip() + "\n\n" + _review_tier_marker(tier)


def _review_tier_marker(tier: int) -> str:
    """Tier of this review, in the review body itself.

    Inline comments carry the pr-piet-tier marker, but a review with zero inline
    comments (all locations unresolvable, or the fallback POST) would otherwise
    have no tier at all and a tier-1 review would misattribute a tier-2 block as
    tier 1 and dismiss it (finding on pr-piet#34, review 6521662978).
    """
    return f"<!-- pr-piet-review-tier:{int(tier)} -->"


def _review_on_head(rv: dict, commit_sha: str) -> bool:
    """Whether this formal review belongs to this head.

    Only bot reviews count. Either the marker in the body, or (for older
    reviews without one) the same commit_id.
    """
    if not (rv.get("user") or {}).get("login", "").endswith("[bot]"):
        return False
    return _review_marker(commit_sha) in (rv.get("body") or "") or (
        rv.get("commit_id") or ""
    ) == commit_sha


def find_reviews_for_head(
    repo: str, pr_number: str, token: str, commit_sha: str
) -> list[dict]:
    """Formele bot-reviews die al op deze head staan.

    Gebruikt de marker in de review-body. Als de marker ontbreekt (oudere
    reviews), vallen we terug op: zelfde commit_id + body die de
    "PR Reviewer Guide"-heading bevat.
    """
    if not commit_sha:
        return []
    found: list[dict] = []
    page = 1
    while True:
        url = f"{API}/repos/{repo}/pulls/{pr_number}/reviews?per_page=100&page={page}"
        reviews = _request("GET", url, token)
        if not isinstance(reviews, list):
            break
        for rv in reviews:
            if _review_on_head(rv, commit_sha):
                found.append(rv)
        if len(reviews) < 100:
            break
        page += 1
    return found


def dismiss_stale_changes_requested(
    repo: str, pr_number: str, token: str, posted: dict, reviewed_sha: str,
    self_tier: int = 1,
) -> int:
    """Dismiss the bot's own earlier CHANGES_REQUESTED reviews superseded by this one.

    GitHub keeps an undismissed CHANGES_REQUESTED review blocking a pull request
    whatever later COMMENT reviews say, and the rulesets here do not dismiss
    reviews on push (oelala #292, 2026-12-27: five non-blocking-only COMMENTED
    reviews on the current head, an older CHANGES_REQUESTED still BLOCKED it).
    A fresh PR-Piet review on the current head with no blocking findings
    supersedes the bot's own blocking reviews from earlier code, so they are
    dismissed with a message naming the superseding review.

    Only reviews by the account that posted ``posted`` (and only when that is a
    bot), carrying PR-Piet's own review head marker (other workflows share the
    github-actions[bot] login) and created before it (id < posted id) are
    touched; a human reviewer's request is never dismissed. Only a block of the same tier is
    superseded: the tier comes from the review body's pr-piet-review-tier marker
    (every review posted by this version carries it), falling back to the
    pr-piet-tier markers on the review's inline comments for older reviews; a
    review with neither counts as tier 1 (the only tier that always ran, matching
    threads_to_resolve). So a tier-1 review never clears a tier-2 block and a
    tier-2 review clears only tier-2 blocks. Returns the number dismissed.
    """
    if not posted_by_bot(posted):
        return 0
    login = ((posted or {}).get("user") or {}).get("login") or ""
    posted_id = (posted or {}).get("id")
    if not login or not isinstance(posted_id, int):
        return 0
    candidates: list[dict] = []
    page = 1
    while True:
        url = f"{API}/repos/{repo}/pulls/{pr_number}/reviews?per_page=100&page={page}"
        reviews = _request("GET", url, token)
        if not isinstance(reviews, list):
            break
        for rv in reviews:
            if rv.get("state") != "CHANGES_REQUESTED":
                continue
            if ((rv.get("user") or {}).get("login") or "") != login:
                continue
            rid = rv.get("id")
            if not isinstance(rid, int) or rid >= posted_id:
                continue
            if not _PR_PIET_REVIEW_MARKER.search(rv.get("body") or ""):
                # Another workflow's review shares the github-actions[bot] login:
                # only a PR-Piet review (head marker) may be superseded.
                continue
            candidates.append(rv)
        if len(reviews) < 100:
            break
        page += 1
    if not candidates:
        return 0
    # The inline pr-piet-tier markers are only a fallback for older reviews
    # without the body tier marker: the PR's review comments are fetched only
    # when a candidate needs them (comment-heavy PRs pay nothing otherwise).
    # A failed comment fetch only skips the candidates that needed it; the
    # body-tier candidates are dismissed regardless.
    need_comments = [
        rv for rv in candidates if review_body_tier(rv.get("body") or "") is None
    ]
    tiers_by_review: dict[int, set[int]] = {}
    comments_ok = True
    if need_comments:
        try:
            page = 1
            while True:
                url = (f"{API}/repos/{repo}/pulls/{pr_number}/comments"
                       f"?per_page=100&page={page}")
                review_comments = _request("GET", url, token)
                if not isinstance(review_comments, list):
                    raise RuntimeError("review-comments antwoord is geen lijst")
                for comment in review_comments:
                    rid = comment.get("pull_request_review_id")
                    match = _THREAD_TIER.search(comment.get("body") or "")
                    if isinstance(rid, int) and match:
                        tiers_by_review.setdefault(rid, set()).add(int(match.group(1)))
                if len(review_comments) < 100:
                    break
                page += 1
        except Exception as exc:  # noqa: BLE001 - only the tier-less candidates suffer
            comments_ok = False
            print("::warning::review-comments niet leesbaar; kandidaten zonder "
                  f"body-tier worden overgeslagen ({exc})", file=sys.stderr)
    stale: list[dict] = []
    for rv in candidates:
        rid = rv.get("id")
        body_tier = review_body_tier(rv.get("body") or "")
        if body_tier is not None:
            tiers = {body_tier}
        else:
            if not comments_ok:
                continue  # tier unknown: skip only this candidate, not the rest
            tiers = tiers_by_review.get(rid) or set()
        if tiers and tiers != {self_tier}:
            continue  # another tier's finding set is not ours to supersede
        if not tiers and self_tier != 1:
            continue  # unmarked (older) reviews count as tier 1
        stale.append(rv)
    dismissed = 0
    for rv in stale:
        rid = rv.get("id")
        message = (
            f"Superseded by PR-Piet review {posted_id} on "
            f"{(reviewed_sha or '')[:8]} with no blocking findings."
        )
        try:
            _request(
                "PUT",
                f"{API}/repos/{repo}/pulls/{pr_number}/reviews/{rid}/dismissals",
                token,
                {"message": message, "event": "DISMISS"},
            )
            dismissed += 1
        except Exception as exc:  # noqa: BLE001 - a failed dismissal never fails the review
            print(
                f"::warning::kon oude CHANGES_REQUESTED review {rid} niet dismissen: {exc}",
                file=sys.stderr,
            )
    return dismissed


def maybe_dismiss_blocks_for_review(
    repo: str, pr_number: str, token: str, posted: dict, reviewed_sha: str, event: str,
    *, body: str = "", had_fresh_body: bool = False, incremental_flag: bool = False,
    keep_threads: bool = False, state_ok: bool = False, self_tier: int = 1,
) -> int:
    """Gate and run the stale-block dismissal after a successful review POST.

    Module-level (was the inner closure inside main) so the wiring is testable:
    the incremental flag, the event and self_tier are forwarded here.
    """
    incremental = review_is_incremental(
        body or "", had_fresh_body, flag=incremental_flag
    )
    if not dismissal_allowed(
        keep_threads=keep_threads, state_ok=state_ok,
        review_is_incremental=incremental,
    ):
        print("(stale CHANGES_REQUESTED niet gedismissed: "
              f"keep_threads={keep_threads} state_ok={state_ok} "
              f"incremental={incremental})", file=sys.stderr)
        return 0
    return maybe_dismiss_stale_blocks(
        repo, pr_number, token, posted, reviewed_sha, event, self_tier=self_tier
    )


def maybe_dismiss_stale_blocks(
    repo: str, pr_number: str, token: str, posted: dict, reviewed_sha: str, event: str,
    self_tier: int = 1,
) -> int:
    """Entry point after a successful review POST: dismiss superseded own blocks.

    Runs only for a review with no blocking findings (event != REQUEST_CHANGES;
    a REQUEST_CHANGES review blocks on its own) and only when the head did not
    move during the run (the review then belongs to an older commit and must not
    clear a block another run may have placed on newer code). Never fatal.
    """
    if event == "REQUEST_CHANGES":
        return 0
    try:
        current_sha = get_pr_head_sha(repo, pr_number, token)
        if head_moved(reviewed_sha, current_sha):
            print("(stale CHANGES_REQUESTED niet gedismissed: head verschoof van "
                  f"{(reviewed_sha or '?')[:8]} naar {(current_sha or '?')[:8]})",
                  file=sys.stderr)
            return 0
        dismissed = dismiss_stale_changes_requested(
            repo, pr_number, token, posted, reviewed_sha or "", self_tier=self_tier
        )
        if dismissed:
            print(f"(stale CHANGES_REQUESTED reviews gedismissed: {dismissed})",
                  file=sys.stderr)
        return dismissed
    except Exception as exc:  # noqa: BLE001 - never fatal
        print(f"::warning::stale CHANGES_REQUESTED dismissen mislukt: {exc}",
              file=sys.stderr)
        return 0


# ---------------------------------------------------------------------------
# Finding state: eerdere bevindingen teruggeven aan de volgende run.
#
# Waarom in onze eigen review-body: pr-agent's eigen finding-state is gegated
# op config.publish_output, en die staat bij ons op false omdat dit script de
# review post. Zonder eigen state ziet het model nooit eerdere bevindingen en
# is elke dedupe-instructie in de prompt onuitvoerbaar (gemeten 2026-11-02).
# De fork leest deze marker uit de nieuwste bot-review en rendert hem in de
# prompt (pr_reviewer._load_previous_findings_context).
# ---------------------------------------------------------------------------

FINDINGS_STATE_MARKER = "pr-piet-findings:v1"
_FINDINGS_STATE_RE = re.compile(
    r"<!--\s*" + FINDINGS_STATE_MARKER + r"\s*(\{.*?\})\s*-->", re.DOTALL
)
_MAX_STATE_FINDINGS = 20
_MAX_STATE_CONTENT = 2000
# Harde grens op de hele state-marker (zie findings_state_marker).
_MAX_STATE_MARKER = 30000
# GitHub weigert een review-body boven 65.536 tekens. De marker deelt die ruimte
# met de gerenderde body, dus de effectieve grens is wat er nog over is
# (blocking bevinding op pr-piet #12: 8 x 5000 tekens gaf 69.948).
GITHUB_BODY_LIMIT = 65536
_BODY_HEADROOM = 500
# Bovengrens voor een kale identiteit ('path::header'); daarboven komt er een
# hash bij in plaats van de key in te korten. Path en header worden NIET
# geclipt: de identiteit moet op de echte waarden werken (en de marker als
# geheel wordt apart begrensd, zie findings_state_marker).
_MAX_STATE_KEY = 400


def _line_number(value) -> int | None:
    """Regelnummers zijn modeloutput: coerced naar int of None.

    Ze gingen ongewijzigd de marker in, dus een model dat hier tekst of een lijst
    neerzet kon de marker-cap omzeilen (blocking bevinding op pr-piet #12).
    """
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if 0 <= number <= 10_000_000 else None


def _finding_key(issue: dict) -> str:
    """Stabiele identiteit: bestand + header (regels verschuiven per commit).

    Korte keys blijven byte-identiek aan vroeger, zodat bestaande markers
    herkend worden. Een path of header boven de clipgrens krijgt een korte
    hash erbij: begrensd qua lengte, maar twee verschillende lange headers
    botsen niet op elkaar.
    """
    path = (issue.get("relevant_file") or "").strip()
    header = (issue.get("issue_header") or "").strip()
    key = f"{path}::{header}"
    # De identiteit wordt NIET geclipt: dat gaf twee problemen tegelijk —
    # her-invoer van bewaarde velden leverde een ander id op (dubbele entry,
    # 'Identity drift') en twee headers die pas ná de clipgrens verschilden
    # botsten ('Cap bypass'). Alleen bij een lange key komt er een hash bij, en
    # die gaat over de RUWE key, zodat hij reproduceerbaar is uit wat we opslaan.
    if len(key) <= _MAX_STATE_KEY:
        return key
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
    return f"{key[:40]}…#{digest}"


def _state_entry(issue: dict, state: str) -> dict:
    content = (issue.get("issue_content") or "").strip()
    if len(content) > _MAX_STATE_CONTENT:
        content = content[:_MAX_STATE_CONTENT].rstrip() + "…"
    entry = {
        "id": _finding_key(issue),
        "state": state,
        # Ruwe waarden: de identiteit en de pr_paths-filter moeten op het echte
        # pad werken. De totale marker wordt apart begrensd (zie
        # findings_state_marker), dus dit kan de bodylimiet niet laten klappen.
        "path": (issue.get("relevant_file") or "").strip(),
        "start_line": _line_number(issue.get("start_line")),
        "end_line": _line_number(issue.get("end_line")),
        "header": (issue.get("issue_header") or "").strip(),
        "content": content,
    }
    return entry


def parse_findings_state(body: str) -> list[dict]:
    """Lees de finding-state uit een review-body; lege lijst als er niets staat."""
    match = _FINDINGS_STATE_RE.search(body or "")
    if not match:
        return []
    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError:
        return []
    findings = payload.get("findings") if isinstance(payload, dict) else None
    return [f for f in findings if isinstance(f, dict)] if isinstance(findings, list) else []


def latest_findings_state(repo: str, pr_number: str, token: str) -> list[dict]:
    """Finding-state uit de nieuwste bot-review die er een bevat."""
    page = 1
    newest: list[dict] = []
    while True:
        url = f"{API}/repos/{repo}/pulls/{pr_number}/reviews?per_page=100&page={page}"
        reviews = _request("GET", url, token)
        if not isinstance(reviews, list):
            break
        for rv in reviews:
            if not (rv.get("user") or {}).get("login", "").endswith("[bot]"):
                continue
            findings = parse_findings_state(rv.get("body") or "")
            if findings:
                newest = findings  # reviews komen oud -> nieuw; laatste wint
        if len(reviews) < 100:
            break
        page += 1
    return newest


def build_findings_state(
    current_issues: list[dict],
    previous: list[dict],
    pr_paths: set[str] | None = None,
) -> list[dict]:
    """Nieuwe state: huidige bevindingen actief, verdwenen eerdere gemarkeerd resolved.

    Een bevinding die in deze run niet meer gevonden wordt, is niet automatisch
    opgelost — de diff kan smaller zijn. Daarom blijft de status ``resolved``
    informatief: de prompt zegt expliciet dat een resolved finding alleen
    opnieuw gemeld mag worden als de code hem herintroduceert.

    ``pr_paths`` is de volledige bestandslijst van de PR. Een bevinding op een pad
    dat de PR niet wijzigt kan geen geldige bevinding zijn (zie de ANCHOR-regel in
    de prompt), dus zo'n spook-entry uit een eerdere run valt hier weg in plaats
    van elke volgende prompt te vervuilen. Bewezen geval: lastsync #7 kreeg een
    verzonnen blokkerende bevinding op `AGENTS.md:86` — een bestand dat de PR nooit
    aanraakt — en die reisde daarna als "resolved" mee in elke prompt. None of een
    lege set betekent: niet filteren (fail-open, bv. als de bestandslijst niet
    opgehaald kon worden).
    """
    current = [_state_entry(i, "active") for i in current_issues if isinstance(i, dict)]
    current_keys = {entry["id"] for entry in current}
    # Markers van vóór de hash-invoering bewaren de kale 'path::header' (met het
    # volledige pad en de volledige header). Reken die vorm ook als match, anders
    # verschijnt een bevinding één ronde dubbel: active met de nieuwe id plus
    # resolved met de oude (blocking bevinding op #12).
    current_keys |= {
        f"{(i.get('relevant_file') or '').strip()}::{(i.get('issue_header') or '').strip()}"
        for i in current_issues
        if isinstance(i, dict)
    }
    resolved = [
        {**entry, "state": "resolved"}
        for entry in previous
        if entry.get("id") not in current_keys
        and entry.get("state") != "resolved"
        # Oudere markers kunnen nog een geclipt pad met vlag bevatten; die
        # bewaren we liever dan hem stil te verliezen.
        and (
            not pr_paths
            or entry.get("path_truncated")
            or entry.get("path") in pr_paths
        )
    ]
    return (current + resolved)[:_MAX_STATE_FINDINGS]


def findings_state_marker(findings: list[dict], max_len: int = _MAX_STATE_MARKER) -> str:
    """HTML-comment met de state; onzichtbaar in de gerenderde review.

    GitHub weigert een review-body boven 65.536 tekens, en een review die niet
    geplaatst kan worden is precies de faalmodus die we niet willen. Daarom
    een harde grens op het marker-payload.

    Er valt van achteren af. Omdat `build_findings_state` actieve bevindingen
    vooraan zet en resolved daarachter, sneuvelen normaal eerst de resolved
    entries — maar dat is geen garantie: is de actieve set zelf te groot, dan
    gaan er ook actieve bevindingen af. Bewust: een marker die de review laat
    mislukken is erger dan een ingekorte state.
    """
    if not findings:
        return ""
    # Van achteren inkorten: normaal zijn dat de resolved-entries (actief staat
    # vooraan), maar bij een te grote actieve set gaat er ook actief af.
    limit = max(0, min(max_len, _MAX_STATE_MARKER))
    trimmed = list(findings)
    while trimmed:
        payload = json.dumps(
            {"findings": trimmed}, ensure_ascii=False, separators=(",", ":")
        )
        marker = f"<!-- {FINDINGS_STATE_MARKER} {payload} -->"
        if len(marker) <= limit:
            return marker
        trimmed = trimmed[:-1]
    # Zelfs één entry past niet: dan liever géén state dan een review die
    # GitHub weigert. Er is geen uitzondering meer die ongecontroleerd teruggeeft.
    return ""


def already_reviewed(repo: str, pr_number: str, token: str, commit_sha: str) -> bool:
    """True als er al een formele bot-review op deze head staat (elke leeftijd)."""
    return bool(find_reviews_for_head(repo, pr_number, token, commit_sha))


def model_in_body(body: str) -> str:
    """The model recorded in a review body ("head `abc` · model `x`"), or ""."""
    match = re.search(r"model `([^`]+)`", body or "")
    return match.group(1) if match else ""


def status_state_from_review_body(body: str) -> str:
    """Derive the status-comment state from an already posted PR-Piet review.

    Used when this run's review is suppressed by the dedupe window: the run that
    posted the existing review owns the verdict, so this run mirrors it instead
    of overwriting the status comment with its own (possibly different) verdict.
    """
    lines = [line.strip() for line in (body or "").splitlines() if line.strip()]
    heading = next(
        (line for line in lines if line.startswith("#")), lines[0] if lines else ""
    ).lower()
    if "nothing to review" in heading:
        return "skipped"
    if "no findings" in heading:
        return "clean"
    return "findings"


def _write_dedupe_skip_state(path: str, review: dict) -> None:
    """Record the existing review's status state for a dedupe-skipped run."""
    if not path:
        return
    try:
        Path(path).write_text(
            status_state_from_review_body(review.get("body") or ""), encoding="utf-8"
        )
    except OSError as exc:  # noqa: BLE001 - the dedupe skip itself must stand
        print(f"kon dedupe-status niet wegschrijven ({exc})", file=sys.stderr)


def minutes_since(timestamp: str) -> float | None:
    """Leeftijd in minuten van een ISO-8601 API-timestamp (None als onbruikbaar)."""
    if not timestamp:
        return None
    try:
        submitted = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if submitted.tzinfo is None:
        submitted = submitted.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - submitted).total_seconds() / 60.0


# ---------------------------------------------------------------------------
# Dedupe as a predicate: the rule the checks in main() apply, callable on an
# already fetched review list. main() runs it again while holding the review
# lock, where the list it sees is the decisive one.
# ---------------------------------------------------------------------------

def _blocking_review(
    reviews: list[dict], head: str, model: str, window_minutes: float | None
) -> tuple[dict, float | None] | None:
    """The review that makes a new one a duplicate, with its age, or None.

    ``window_minutes is None`` is the fallback route (no fresh review JSON):
    any earlier bot review of this head blocks, whatever its model or age,
    which is what ``already_reviewed`` decides. A number is the fresh-JSON
    route: only a review of the same model inside the window blocks, and a
    window of 0 never blocks.
    """
    if window_minutes is not None and window_minutes <= 0:
        return None
    for review in reviews or []:
        if not _review_on_head(review, head):
            continue
        age = minutes_since(review.get("submitted_at") or "")
        if window_minutes is None:
            # The fallback route never posts a second opinion, so a review by
            # another model is just as much a duplicate here.
            return review, age
        if (
            model_in_body(review.get("body") or "") == (model or "")
            and age is not None
            and age <= window_minutes
        ):
            return review, age
    return None


def must_post(
    reviews: list[dict], head: str, model: str, window_minutes: float | None
) -> bool:
    """True when nothing on this head already makes this post a duplicate."""
    return _blocking_review(reviews, head, model, window_minutes) is None


# ---------------------------------------------------------------------------
# Review lock: one run at a time posts a review for this (PR, head_sha).
#
# The dedupe above is a check-then-act: two runs that both pass it both post
# (docs/design-review-lock.md). This lock is held from just before the first
# POST until the review exists, so a run that acquires it afterwards finds that
# review in the re-check under the lock.
# ---------------------------------------------------------------------------

LOCK_ATTEMPTS = 6
LOCK_WAIT_SECONDS = 5
# Age at which the lock of a provably dead run may be reaped.
LOCK_REAP_AGE_MINUTES = 5.0
# A lock older than this cannot belong to a live owner: the review job's cap is
# 60 minutes, so this sits above any run that could still be posting. It is the
# only way to retire a lock whose run cannot be read (no `actions: read`).
LOCK_STALE_MINUTES = 90.0

# A lock comment holds the marker and nothing else. The pattern is anchored to
# the whole body on purpose: the same marker inside a review, a code fence or a
# log line describes the lock, it is not one.
_LOCK_MARKER = re.compile(
    r"\A\s*<!--\s*pr-piet-lock:v1\s+head=(?P<head>\S+)\s+run=(?P<run>\S+)"
    r"\s+at=(?P<at>\S+)\s*-->\s*\Z"
)


def review_lock_marker(head: str, run_id: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"<!-- pr-piet-lock:v1 head={head} run={run_id} at={stamp} -->"


def _parse_lock(comment: dict) -> dict | None:
    """The lock this comment carries, or None when it carries none."""
    match = _LOCK_MARKER.match(comment.get("body") or "")
    if not match:
        return None
    return {
        "id": comment.get("id"),
        "head": match.group("head"),
        "run": match.group("run"),
        "at": match.group("at"),
        "created_at": comment.get("created_at") or "",
    }


def lock_candidates(comments: list[dict], head: str) -> list[dict]:
    """Locks for this head, lowest comment id first."""
    locks: list[dict] = []
    for comment in comments or []:
        lock = _parse_lock(comment)
        if lock is not None and lock["head"] == head and lock["id"] is not None:
            locks.append(lock)
    locks.sort(key=lambda lock: lock["id"])
    return locks


def run_is_live(repo: str, run_id: str, token: str, age_minutes: float | None = None) -> bool:
    """Whether the run behind a lock can still be posting.

    A completed or a cancelled run proves the owner is gone. So does a lock that
    outlived every possible job: `LOCK_STALE_MINUTES` is above the review job's
    60-minute cap, so an older lock cannot belong to a live owner.

    The age test is not a fallback for convenience. Reading a run needs
    `actions: read`, which the review job deliberately does not grant (it holds
    only contents/issues/pull-requests, so untrusted PR content cannot reach
    workflow data). Without the age rule a lock left by a cancelled run could
    never be proven dead, and it would sit on the pull request forever.

    Any other answer — queued, in_progress, an unknown status, an API error
    before the age limit — counts as live: a lock is only taken from an owner
    that is provably gone.
    """
    if age_minutes is not None and age_minutes > LOCK_STALE_MINUTES:
        return False
    try:
        run = _request("GET", f"{API}/repos/{repo}/actions/runs/{run_id}", token)
    except Exception:  # noqa: BLE001 - an unprovably dead run counts as live
        return True
    return (run or {}).get("status") not in ("completed", "cancelled")


def release_review_lock(repo: str, token: str, comment_id: int) -> None:
    """Delete a lock comment. Raises when GitHub refuses."""
    _request("DELETE", f"{API}/repos/{repo}/issues/comments/{comment_id}", token)


def _lock_stamp(lock: dict) -> str:
    """The timestamp to age a lock by.

    GitHub's own `created_at` is authoritative; the marker's `at` is this
    script's own stamp and only a fallback for a comment whose `created_at` the
    API did not include.
    """
    return lock.get("created_at") or lock.get("at") or ""


def _discard_lock(repo: str, token: str, comment_id: int) -> None:
    """Best-effort removal of a lock this run created and does not keep.

    Never raises: the caller is either already failing, or about to retry, and
    neither may be turned into a different outcome by a failed delete. A lock
    that survives is reaped by a later run on the same head.
    """
    try:
        release_review_lock(repo, token, comment_id)
    except Exception as exc:  # noqa: BLE001 - cleanup is never fatal
        print(f"::warning::review-lock {comment_id} not removed: {exc}",
              file=sys.stderr)


def _reap_dead_locks(repo: str, token: str, dead: list[dict]) -> None:
    """Delete locks whose owner is dead and that are past the margin.

    Best effort: a lock that survives is not in the way (its owner is dead, so
    it never blocks) and nothing here may cost the review.
    """
    for lock in dead:
        age = minutes_since(lock.get("created_at") or lock.get("at") or "")
        if age is None or age < LOCK_REAP_AGE_MINUTES:
            continue
        try:
            release_review_lock(repo, token, lock["id"])
            print(
                f"(review-lock {lock['id']} of dead run {lock['run']} reaped)",
                file=sys.stderr,
            )
        except Exception as exc:  # noqa: BLE001 - reaping is never fatal
            print(
                f"::warning::review-lock {lock['id']} not reaped: {exc}",
                file=sys.stderr,
            )


def acquire_review_lock(
    repo: str, pr_number: str, head: str, token: str, run_id: str
) -> int | None:
    """Create this run's lock for ``head`` and return its comment id.

    None means this run holds no lock: after every attempt a live owner was
    still there, or GitHub refused the comment. The caller then lets the review
    go through without a lock — a missing review costs more than a rare
    duplicate.
    """
    for attempt in range(1, LOCK_ATTEMPTS + 1):
        live: list[dict] = []
        dead: list[dict] = []
        for lock in lock_candidates(fetch_issue_comments(repo, pr_number, token), head):
            age = minutes_since(_lock_stamp(lock))
            if run_is_live(repo, lock["run"], token, age):
                live.append(lock)
            else:
                dead.append(lock)
        _reap_dead_locks(repo, token, dead)
        if live:
            print(
                f"(review-lock: head {head[:8]} is held by run "
                f"{live[0]['run']} (attempt {attempt}/{LOCK_ATTEMPTS}))",
                file=sys.stderr,
            )
            if attempt < LOCK_ATTEMPTS:
                time.sleep(LOCK_WAIT_SECONDS)
            continue
        try:
            created = _request(
                "POST",
                f"{API}/repos/{repo}/issues/{pr_number}/comments",
                token,
                {"body": review_lock_marker(head, run_id)},
            )
        except RuntimeError as exc:
            # A refused comment (permissions, rate limit) is an outcome of this
            # attempt, not a crash: the review continues without a lock.
            print(f"::warning::review-lock not created: {exc}",
                  file=sys.stderr)
            return None
        my_id = (created or {}).get("id")
        if my_id is None:
            print("::warning::review-lock: GitHub returned no comment id",
                  file=sys.stderr)
            return None
        # From here on this run owns a comment. Anything that fails before the
        # id is handed back must remove it: the caller only releases a lock it
        # was given, so an exception here would orphan the comment and, with no
        # `actions: read` to prove the owner dead, block this head until the
        # stale-age rule retires it.
        try:
            live_ids = [
                lock["id"]
                for lock in lock_candidates(
                    fetch_issue_comments(repo, pr_number, token), head
                )
                if run_is_live(repo, lock["run"], token,
                               minutes_since(_lock_stamp(lock)))
            ]
        except Exception:
            _discard_lock(repo, token, my_id)
            raise
        if live_ids and min(live_ids) == my_id:
            print(
                f"(review-lock: comment {my_id} on head {head[:8]} is this run's)",
                file=sys.stderr,
            )
            return my_id
        print(
            f"(review-lock: comment {my_id} lost the tie-break to comment "
            f"{min(live_ids) if live_ids else '?'} and is removed)",
            file=sys.stderr,
        )
        _discard_lock(repo, token, my_id)
    print(
        f"::warning::review-lock for head {head[:8]} not acquired after "
        f"{LOCK_ATTEMPTS} attempts; the review continues without a lock",
        file=sys.stderr,
    )
    return None


def get_added_lines_per_file(repo: str, pr_number: str, token: str) -> dict[str, set[int] | range]:
    """Bouw {path: set(regelnummers)} van TOEGEVOEGDE regels (nieuwe nummering).

    GitHub's reviews REST API kan alleen inline comments plaatsen op een
    'line' (side RIGHT) die in de PR-diff staat als toegevoegde regel ('+');
    anders geeft het 422 "Line could not be resolved". Deze functie berekent
    uit de patch-hunks per bestand de set van nieuwe regelnummers die '+' zijn.
    Voor een patchless `added` bestand is dat een `range` (1..additions): een
    range ondersteunt `in` in O(1) zonder elk regelnummer te materialiseren.
    """
    added: dict[str, set[int] | range] = {}
    page = 1
    while True:
        url = f"{API}/repos/{repo}/pulls/{pr_number}/files?per_page=100&page={page}"
        files = _request("GET", url, token)
        if not isinstance(files, list):
            break
        for f in files:
            path = f.get("filename", "")
            patch = f.get("patch", "") or ""
            lines_set = added.setdefault(path, set())
            if not patch:
                # GitHub omits `patch` (has_patch false) for very large diffs, but
                # the reviews API still resolves inline comments on their lines:
                # an added file is all '+' lines 1..additions (probe on
                # m0nklabs/pr-piet-test#53: lines 100 and 6000 accepted). A huge
                # modified file without a patch gives no way to separate added
                # from context lines, so it stays skipped (422 guard).
                if f.get("status") == "added":
                    additions = f.get("additions") or 0
                    if isinstance(additions, int) and additions > 0:
                        # A range answers `line in ...` in O(1) without building a
                        # set with one entry per line of a very large added file.
                        added[path] = range(1, additions + 1)
                        lines_set = added[path]
                continue
            new_line: int | None = None
            for line in patch.splitlines():
                if line.startswith("@@") and new_line is None:
                    # hunk header: @@ -old,count +new,count @@
                    m = re.search(r"\+(\d+)(?:,\d+)? @@", line)
                    if m:
                        new_line = int(m.group(1))
                    continue
                if new_line is None:
                    continue
                if line.startswith("+") and not line.startswith("+++"):
                    lines_set.add(new_line)
                    new_line += 1
                elif line.startswith("-") and not line.startswith("---"):
                    continue  # verwijderde regel: telt niet in de nieuwe nummering
                elif line.startswith(" "):
                    new_line += 1  # contextregel: wel in nieuwe nummering
                elif line.startswith("@@") and new_line is not None:
                    # nieuwe hunk
                    m = re.search(r"\+(\d+)(?:,\d+)? @@", line)
                    if m:
                        new_line = int(m.group(1))
                # "\ No newline..." etc.: negeer
        if len(files) < 100:
            break
        page += 1
    return added


_SUGGESTION_FENCE_RE = re.compile(r"```suggestion\n.*?\n```", re.DOTALL)


def filter_resolvable_comments(
    comments: list[dict], added_lines: dict[str, set[int] | range]
) -> tuple[list[dict], int]:
    """Houd alleen comments waarvan (path, line) op een toegevoegde diff-regel ligt.

    Retourneert (resolvable_comments, aantal_overgeslagen). Niet-resolvable
    threads (bv. op een pure-deletie-regel) worden overgeslagen i.p.v. dat de
    héle review faalt met 422.

    Multi-line comments (met start_line, uit een suggested_fix over meerdere
    regels) vereisen dat BEIDE eindpunten op toegevoegde regels liggen; anders
    degraderen we naar een single-line comment zonder suggestion-fence (de
    fence zou bij toepassing anders maar één regel vervangen).
    """
    kept: list[dict] = []
    skipped = 0
    for c in comments:
        path = c.get("path", "")
        line = c.get("line")
        start = c.get("start_line")
        if path not in added_lines or not isinstance(line, int):
            skipped += 1
            continue
        if line not in added_lines[path]:
            skipped += 1
            continue
        if isinstance(start, int) and start < line:
            if start in added_lines[path]:
                kept.append(c)
            else:
                # start_line niet resolvable: degradeer naar tekst-only
                c.pop("start_line", None)
                c["body"] = _SUGGESTION_FENCE_RE.sub("", c.get("body", "")).rstrip()
                kept.append(c)
        else:
            kept.append(c)
    return kept, skipped


# ---------------------------------------------------------------------------
# Review-data
# ---------------------------------------------------------------------------

def load_review_json(path: str) -> dict:
    """Lees de pr-agent output-JSON ({"review": {...}})."""
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def extract_key_issues(review_data: dict) -> list:
    """Haal key_issues_to_review uit de JSON (met fallback op nested keys).

    ``{"review": "text"}`` is geldige JSON en garbage invoer; het mag geen AttributeError
    opleveren maar "geen bevindingen" betekenen — met de wetenschap dat has_findings_section()
    diezelfde payload als onbekend aanmerkt en een APPROVE dus weigert.
    """
    if not isinstance(review_data, dict):
        return []
    review = review_data.get("review") or review_data
    if not isinstance(review, dict):
        return []
    issues = review.get("key_issues_to_review")
    if not isinstance(issues, list):
        return []
    return issues


# ---------------------------------------------------------------------------
# Verdict-gradering (advies guardian-llmprovider-gateway PR #12, 2026-08-30):
# REQUEST_CHANGES is voorbehouden aan geverifieerde blokkerende bevindingen.
# Zijn álle bevindingen expliciet niet-geverifieerd ([hypothetical]/[backlog]
# tag of "UNCERTAIN:"-inhoud), dan COMMENT — de merge-poort mag niet afhangen
# van de kans dat de reviewer toevallig niets vindt.
#
# Operator-besluit 2026-11-29 (optie A): een review ZONDER enige bevinding is
# een APPROVE. Reden: de bot keurde nooit goed en de ruleset dismisset geen
# reviews bij een push, dus een oude REQUEST_CHANGES blokkeerde een PR
# permanent — ook nadat alle bevindingen waren opgelost en de nieuwe head
# schoon was gereviewd. Goedkeuren is niet mergen: de workflow merget nooit en
# required_approving_review_count staat op 0.
# Een bevinding ZONDER classificatie-tag telt sinds 2026-11-02 als
# NIET-blokkerend (zie verdict_from_review); het aantal wordt gelogd zodat
# prompt-niet-naleving zichtbaar blijft.
# ---------------------------------------------------------------------------
_NONBLOCKING_TAG_RE = re.compile(r"\[(hypothetical|backlog)\]", re.IGNORECASE)
_VERIFIED_TAG_RE = re.compile(r"\[verified-bug\]", re.IGNORECASE)


def _issue_is_verified(issue: dict) -> bool:
    """True als de bevinding als geverifieerd is geclassificeerd.

    Alleen ``[verified-bug]`` telt: de prompt definieert dat als "je hebt het
    faalpad gevolgd en kunt het concrete trigger-scenario benoemen". Een
    bevinding met een lage-confidence-marker (``UNCERTAIN: ...``) is per
    definitie niet geverifieerd, ook als het label er toch op staat.
    """
    header = (issue.get("issue_header") or "")
    content = (issue.get("issue_content") or "").strip()
    if not _VERIFIED_TAG_RE.search(header):
        return False
    return not content[:120].lower().startswith("uncertain")


def _no_reviewable_files(review_data: dict | None) -> bool:
    """True when the reviewer reported that nothing survived its file filters.

    pr-agent writes `no_reviewable_files` into the review JSON when every changed
    file was filtered out (`.gitignore`, lockfiles, generated code), so the diff it
    analysed was empty. That is not a model failure: the PR simply has nothing to
    review, and the run must stay green instead of reporting "review failed".
    """
    if not isinstance(review_data, dict):
        return False
    # De action schrijft de review-JSON VLAM (key_issues_to_review/... op
    # top-level), terwijl dezelfde data genest kan voorkomen. Zelfde fallback als
    # extract_key_issues: zonder die fallback las deze helper de vlakke vorm nooit
    # en viel de review-body terug op "no findings" (bewezen in productie,
    # lastsync #6 review 5817619152, 2026-11-08).
    review = review_data.get("review") or review_data
    if not isinstance(review, dict):
        return False
    return bool(review.get("no_reviewable_files"))


def verdict_from_review(review_data: dict) -> tuple[str, int, int, int]:
    """Bepaal (event, #blocking, #non-blocking, #untagged) uit de review-JSON.

    Operator-besluit 2026-11-02 (Codex-rubric, "P0 only for universal issues
    that do not depend on any assumptions"): **alleen** ``[verified-bug]``
    blokkeert een merge. ``[hypothetical]``, ``[backlog]``, ``UNCERTAIN:`` én
    ongetagde bevindingen geven COMMENT.

    Ongetagd is bewust niet-blokkerend: de prompt schrijft het label verplicht
    voor, dus een ongetagde bevinding betekent dat het model zijn eigen
    classificatie niet gaf — en dan mogen we niet namens hem blokkeren. Het
    aantal ongetagde wordt teruggegeven zodat de caller prompt-non-compliance
    kan loggen in plaats van hem stil te negeren.
    """
    issues = [i for i in extract_key_issues(review_data) if isinstance(i, dict)]
    blocking = sum(1 for i in issues if _issue_is_verified(i))
    untagged = sum(
        1
        for i in issues
        if not _VERIFIED_TAG_RE.search(i.get("issue_header") or "")
        and not _NONBLOCKING_TAG_RE.search(i.get("issue_header") or "")
    )
    nonblocking = len(issues) - blocking
    if blocking:
        event = "REQUEST_CHANGES"
    elif issues or not has_findings_section(review_data):
        # Something to say that does not block, or no findings section at all (garbage or
        # truncated payload): a comment, never an approval.
        event = "COMMENT"
    else:
        # A findings list that exists and is empty: nothing to say, only a verdict
        # (2026-11-29, optie A).
        event = "APPROVE"
    return event, blocking, nonblocking, untagged


def has_findings_section(review_data: dict | None) -> bool:
    """True when the payload actually carries a findings list, empty or not.

    "No findings" and "this payload has no findings field at all" are different facts: the second
    is a garbage or truncated review, and grading it APPROVE would approve a review that never
    happened — which also clears a stale CHANGES_REQUESTED blocker.
    """
    if not isinstance(review_data, dict):
        return False
    review = review_data.get("review") or review_data
    if not isinstance(review, dict):
        # `{"review": "text"}` is valid JSON and garbage input; it has no findings section.
        return False
    return isinstance(review.get("key_issues_to_review"), list)


UNKNOWN_FINDINGS = -1


def approve_blocked_by(review_data: dict | None) -> int:
    """How many findings make an APPROVE a lie (0 == safe to approve).

    *Any* finding vetoes an approval, not only a blocking one: the policy is that APPROVE means
    "this review has nothing in it". A [hypothetical] finding is graded COMMENT for exactly that
    reason — an APPROVE would clear a stale CHANGES_REQUESTED block without the finding having been
    read. Defense-in-depth lives here rather than in main() so it can be tested: verdict_from_review
    already refuses to approve a review with findings, but --event APPROVE is a CLI option and must
    not bypass that.
    """
    if not has_findings_section(review_data):
        # Unknown provenance: refuse rather than approve. -1 signals "no findings section at
        # all", which is a different reason from "findings exist" and must read differently.
        return UNKNOWN_FINDINGS
    return len(extract_key_issues(review_data))


def is_contentless_review(
    body: str, comments: list, review_data: dict | None
) -> bool:
    """Operator-beleid 2026-09-24 (guardian PR #27): een review zonder
    bevindingen post NIETS — lege "No major issues detected"-reviews zijn
    spam. De groene workflow-run is het signaal.

    True alleen als: de body het clean-marker bevat, er geen inline
    comments/suggesties zijn, én de review-JSON (als die er is) ook geen
    key-issues heeft. Tegenstrijdige output (body zegt clean, JSON heeft
    wél bevindingen) is géén contentless review — de JSON wint.
    """
    if not body or "no major issues detected" not in body.lower():
        return False
    if comments:
        return False
    if review_data is not None and extract_key_issues(review_data):
        return False
    return True


# Identity-markers die pr-agent zelf in zijn review-comments zet. Wij
# schrijven ze in ONZE formele review-body, zodat de pr-agent-fork ze ook in
# formele reviews kan vinden (fork-patch #6, 2026-10-03): pr-piet ruimt de
# pr-agent guide-comments bewust op (één-post-beleid), dus zonder marker in
# de review-body vindt `/review -i` nooit een anker en draait elke push een
# volledige review.
PR_REVIEW_IDENTITY_FULL = "<!-- pr-agent:review:full -->"
PR_REVIEW_IDENTITY_INCREMENTAL = "<!-- pr-agent:review:incremental -->"
DEFAULT_REVIEW_HEADING = "PR Reviewer Guide"


def identity_for_body(raw_body: str, heading: str = DEFAULT_REVIEW_HEADING) -> str:
    """Kies de pr-agent-identity-marker op basis van de verse review-comment.

    Een incrementele review ('## Incremental <heading>') krijgt de
    incremental-marker, al het andere de full-marker. Zo blijft de fork het
    anker correct classificeren wanneer hij onze formele reviews scant.

    De heading is configureerbaar (`pr_reviewer.review_heading`), dus de
    incrementele variant wordt afgeleid in plaats van hardcoded: anders breekt
    de detectie zodra een deployment een eigen heading zet.
    """
    incremental_heading = f"Incremental {heading}"
    return (
        PR_REVIEW_IDENTITY_INCREMENTAL
        if incremental_heading in (raw_body or "")
        else PR_REVIEW_IDENTITY_FULL
    )


# Answer hint under every review that carries findings (operator request 2026-12-24).
# The next review reads only the last reply of a RESOLVED bot thread as a
# `dismissed` finding (fork: _load_dismissed_key_issues -> render_previous_findings);
# a PR conversation comment never reaches the reviewer prompt. The hint is wrapped in
# <sub> so it is small on GitHub; an agent reads the raw body anyway.
def answer_hint(dedupe_window_minutes: float | None = 15.0) -> str:
    """The <sub> hint under a review with findings, with the effective dedupe window.

    Mirrors _blocking_review()'s window_minutes semantics:
    - a positive number is the --dedupe-window-minutes value (argparse: type
      float, default 15.0): a review of the same model on this head inside that
      many minutes blocks, and the hint quotes the number;
    - 0 disables the fresh-JSON dedupe, so the hint has no duplicate sentence;
    - None is the fallback route (no fresh review JSON), where any earlier bot
      review of the head blocks whatever its model or age. render_review_body
      only runs on the fresh-JSON route in main(), so None never reaches it there.
    """
    text = (
        "<sub>Answering a finding: reply in its thread and resolve the thread (a thread "
        "PR-Piet resolves itself does not count) — the next PR-Piet review reads the last "
        "reply as a dismissed finding. A comment in the PR conversation is not read."
    )
    if dedupe_window_minutes is None:
        text += (
            " A /review on a head that already has a PR-Piet review is skipped as a "
            "duplicate — push a commit."
        )
    elif dedupe_window_minutes > 0:
        text += (
            f" A /review within {dedupe_window_minutes:g} minutes of the previous PR-Piet "
            "review on the same head and model is skipped as a duplicate — wait out the "
            "window or push a commit."
        )
    return text + "</sub>"


def render_review_body(
    review_data: dict | None,
    commit_sha: str = "",
    identity: str = PR_REVIEW_IDENTITY_FULL,
    model_label: str = "",
    dedupe_window_minutes: float | None = 15.0,
) -> str:
    """Zakelijke review-body uit de review-JSON (operator-wens 2026-10-03).

    Geen "PR Reviewer Guide 🔍"-tabel met effort-bolletjes en
    observatie-rijtjes: alleen de uitslag, één meta-regel en de
    bevindingen zelf. De inline suggesties (Apply-knop) komen uit
    comments[] en blijven ongewijzigd.
    """
    issues = [
        i for i in extract_key_issues(review_data or {}) if isinstance(i, dict)
    ]
    # Zelfde regel als verdict_from_review: alleen [verified-bug] is blokkerend,
    # zodat de kop van de review-body nooit iets anders zegt dan het verdict.
    blocking = [i for i in issues if _issue_is_verified(i)]
    nonblocking = [i for i in issues if not _issue_is_verified(i)]

    no_reviewable = _no_reviewable_files(review_data)
    if no_reviewable:
        heading = "## PR-Piet review — nothing to review"
    elif blocking:
        heading = "## PR-Piet review — changes requested"
    elif issues:
        heading = "## PR-Piet review — non-blocking findings"
    else:
        heading = "## PR-Piet review — no findings"

    meta_bits = []
    if commit_sha:
        meta_bits.append(f"head `{commit_sha[:8]}`")
    if model_label:
        # Which model actually produced this review: with /review=<model> the
        # check name still shows the configured label, so the body is the
        # authoritative record.
        meta_bits.append(f"model `{model_label}`")
    if issues:
        counts = f"{len(blocking)} blocking"
        if nonblocking:
            counts += f", {len(nonblocking)} non-blocking"
        meta_bits.append(counts)

    lines = [heading]
    if identity:
        # Marker DIRECT ná de heading: de identity-matcher van de fork kijkt
        # alleen in de eerste 5 regels (comment_identity
        # ._REVIEW_IDENTITY_HEADER_LINES) en pr-agent zelf zet zijn marker
        # ook meteen onder de kop (add_comment_identity). Achteraan geplakt
        # betekent: anker gemist zodra er bevindingen zijn (bewezen in E2E,
        # pr-piet-test PR #22).
        lines.append(identity)
    if meta_bits:
        lines += ["", " · ".join(meta_bits)]

    if issues:
        lines += ["", "### Findings", ""]
        for idx, issue in enumerate(issues, start=1):
            header = (issue.get("issue_header") or "Finding").strip()
            path = (issue.get("relevant_file") or "").strip()
            line_no = str(
                issue.get("end_line") or issue.get("start_line") or ""
            ).strip()
            where = ""
            if path and line_no:
                where = f" — `{path}:{line_no}`"
            elif path:
                where = f" — `{path}`"
            tag = "" if _issue_is_verified(issue) else " (non-blocking)"
            lines.append(f"{idx}. **{header}**{tag}{where}")
            content = (issue.get("issue_content") or "").strip()
            for text_line in content.splitlines():
                if text_line.strip():
                    lines.append(f"   {text_line.strip()}")
            lines.append("")
        lines.append(answer_hint(dedupe_window_minutes))
    elif no_reviewable:
        lines += [
            "",
            "Every changed file in this PR is filtered out before review "
            "(`.gitignore`, lockfiles, generated or vendored code), so there is "
            "nothing to analyse. This is not a failure: no review was needed.",
        ]
    else:
        lines += ["", "No blocking issues were found in the changed files."]

    return "\n".join(lines).rstrip()


def key_issue_location_marker(path: str, body: str, start_line: int, end_line: int) -> str:
    """Return the upstream `pr-agent-key-issue-location` marker for an inline finding.

    Same formula as the fork's inline_comment_dedup.key_issue_fingerprint() /
    key_issue_location_fingerprint(). The fork's dismissed-thread reader
    (_load_dismissed_key_issues -> _iter_review_threads) only accepts a thread
    whose root comment carries this marker; without it a human-resolved thread
    with a reply never reaches the next review as a dismissed finding.
    """
    body_fp = hashlib.sha256(f"{path}|{body}".encode("utf-8")).hexdigest()[:12]
    location_fp = hashlib.sha256(
        f"{body_fp}|{start_line}|{end_line}".encode("utf-8")
    ).hexdigest()[:12]
    return f"<!-- pr-agent-key-issue-location: {location_fp} -->"


def build_inline_comments(review_data: dict, tier: int = 1) -> list:
    """Vertaal key-issues naar comments[] voor de reviews API.

    Gebruikt de nieuwe-lijn-nummering (line/side RIGHT) — robuuster dan
    diff-position en wat Copilot/nieuwe API ook gebruikt.

    Bevat een issue een `suggested_fix` (onze pr-agent-fork vraagt hierom bij
    `pr_reviewer.require_suggested_fix=true`, single-call-modus), dan krijgt de
    inline comment een ```suggestion```-fence met de exacte vervangingscode ->
    GitHub toont een "Apply"-knop. Een fix over meerdere regels
    (start_line < end_line) wordt een multi-line comment (start_line + line),
    zodat de fence bij toepassing het hele bereik vervangt.
    """
    comments = []
    for issue in extract_key_issues(review_data):
        if not isinstance(issue, dict):
            continue
        path = (issue.get("relevant_file") or "").strip()
        try:
            start_line = int(str(issue.get("start_line", 0)).strip())
            end_line = int(str(issue.get("end_line", 0)).strip())
        except (TypeError, ValueError):
            start_line, end_line = 0, 0
        content = (issue.get("issue_content") or "").strip()
        header = (issue.get("issue_header") or "Issue").strip()
        if not path or not content or start_line < 1 or end_line < start_line:
            continue
        body = f"**{header}**\n\n{content}" if header != "Issue" else content
        comment = {"path": path, "line": end_line, "side": "RIGHT", "body": body}
        # Onze fork vroeg `suggested_fix`; upstream (en dus de gesynchroniseerde
        # fork) gebruikt `improved_code` met `existing_code` ernaast. Beide
        # lezen houdt de Apply-knop werken vóór én ná die sync.
        #
        # De inhoud gaat VERBATIM de fence in: alleen leidende en sluitende
        # regeleindes gaan eraf. Een `.strip()` op de hele string sloopt de
        # inspringing van de eerste regel, en een vervanging binnen een functie
        # belandt dan op kolom 0 -- GitHub past de suggestion letterlijk toe, dus
        # dat breekt de code (bevinding op PR #24). `.strip()` blijft wel de
        # leegte-test, zodat witruimte-only geen lege fence oplevert.
        fix_raw = issue.get("suggested_fix") or issue.get("improved_code") or ""
        if fix_raw.strip():
            fix = fix_raw.strip("\r\n")
            comment["body"] = f"{body}\n\n```suggestion\n{fix}\n```"
        # Herkomstmarkering als ALLERLAATSTE regel, en de parser ankerT op het
        # einde: anders leest hij een markering die het model citeert in zijn
        # eigen bevinding (bewezen op #18) en sluit hij de verkeerde tier.
        if start_line < end_line:
            comment["start_line"] = start_line
        # Herkomstmarkering als ALLERLAATSTE regel; de parser ankert op het
        # einde. Anders leest hij een markering die het model citeert in zijn
        # eigen bevinding (bewezen op #18) en sluit hij de verkeerde tier.
        # Upstream key-issue marker vóór de tier-markering: de fork leest
        # alleen threads met deze marker terug als dismissed finding.
        comment["body"] = (
            f"{comment['body']}\n\n{key_issue_location_marker(path, body, start_line, end_line)}"
        )
        comment["body"] = f"{comment['body']}\n\n<!-- pr-piet-tier:{tier} -->"
        comments.append(comment)
    return comments


# ---------------------------------------------------------------------------
# /improve (code suggestions): ```diff``` in de "PR Code Suggestions"-comment
# omzetten naar ```suggestion```-fences (GitHub "Apply"-knop).
# ---------------------------------------------------------------------------

# Link-formaat in de suggestie-comment:
#   [src/foo.py [12-18]](https://github.com/.../pull/4/files#diff-<sha>R12-R18)
_DIFF_ANCHOR_RE = re.compile(
    r"\[(?P<file>[^\]]+?)\s*\[?(?P<start>\d+)(?:-(?P<end>\d+))?\]?"
    r"\]\((?P<url>[^)]*#diff-[0-9a-f]+R(?P<rstart>\d+)(?:-R(?P<rend>\d+))?)"
)

_DIFF_BLOCK_RE = re.compile(r"```diff\n(?P<body>.*?)```", re.DOTALL)


def _parse_suggestion_diff(diff_body: str) -> str:
    """Haal de voorgestelde code (+ regels) uit een ```diff```-blok.

    De verbeterde code bestaat uit de '+ ' regels (zonder het '+' prefix).
    Contextregels (spatie) horen bij beide; we gebruiken de '+' regels als de
    nieuwe code voor de ```suggestion```-fence.
    """
    lines = diff_body.splitlines()
    out: list[str] = []
    for line in lines:
        if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
            continue
        if line.startswith("+"):
            out.append(line[1:])
        elif line.startswith(" ") or line.startswith("\\"):
            out.append(line[1:])
        # '- ' verwijderde regels: niet opnemen (het is de NIEUWE code)
    return "\n".join(out)


def build_suggestion_comments(suggestions_body: str) -> list:
    """Zet de 'PR Code Suggestions ✨'-comment om naar suggestion-comments[].

    Elke ```diff```-blok met een diff-anchor ([file [start-end]](...#diff-...R...))
    wordt een inline comment met een ```suggestion```-fence (de voorgestelde
    code) -> GitHub toont een "Apply"-knop, zoals Copilot-suggesties.
    """
    if not suggestions_body:
        return []
    comments = []
    # Per suggestie: een anchor-geparaf meteen gevolgd door een ```diff```-blok.
    # We scannen op het patroon anchor ... ```diff ... ```.
    idx = 0
    while True:
        m = _DIFF_ANCHOR_RE.search(suggestions_body, idx)
        if not m:
            break
        rel_file = (m.group("file") or "").strip()
        a_start = int(m.group("start"))
        a_end = int(m.group("end") or m.group("start"))
        # Zoek het dichtstbijzijnde ```diff```-blok NA deze anchor
        blk = _DIFF_BLOCK_RE.search(suggestions_body, m.end())
        if blk:
            new_code = _parse_suggestion_diff(blk.group("body"))
            line = a_end
            # tussen de anchor en het diff-blok kan 'suggestion_content' staan;
            # gewoon de fence geven is voldoende voor de Apply-knop.
            comment_body = (
                f"**Suggestion:**\n\n"
                f"[{rel_file} {a_start}-{a_end}]({m.group('url')})\n\n"
                f"```suggestion\n{new_code.rstrip()}\n```"
            )
            comments.append(
                {
                    "path": rel_file,
                    "line": line,
                    "side": "RIGHT",
                    "body": comment_body,
                }
            )
            idx = blk.end()
        else:
            idx = m.end()
    return comments


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


REVIEW_FAILURE_PHRASE = "Failed to review PR"


def find_review_failure(comments: list[dict], since: str = "") -> str | None:
    """Return the created_at of the newest fresh pr-agent failure comment.

    pr-agent catches model errors itself, posts an issue comment starting
    with "Failed to review PR" and exits 0. Without this check a failed
    model call ends as a green run (silent degradation, hard rule 2).
    Only github-actions[bot] comments newer than `since` count, so a human
    quoting the phrase can never trigger the fail-safe.
    """
    newest = None
    for comment in comments or []:
        if (comment.get("user") or {}).get("login") != "github-actions[bot]":
            continue
        if REVIEW_FAILURE_PHRASE not in (comment.get("body") or ""):
            continue
        created = comment.get("created_at") or ""
        if since and created < since:
            continue
        if newest is None or created > newest:
            newest = created
    return newest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr-number", required=True)
    parser.add_argument("--review-json", help="pr-agent output-JSON bestand")
    parser.add_argument("--heading", default="PR Reviewer Guide",
                        help="heading van de pr-agent review-comment (fallback body)")
    parser.add_argument(
        "--incremental",
        action="store_true",
        help="Deze review dekt alleen de delta (push-trigger of /review -i); "
             "dan worden geen threads opgeruimd.",
    )
    parser.add_argument(
        "--resolve-plan-out",
        default="",
        help="Schrijf de thread-IDs die opgeruimd moeten worden als JSON naar "
             "dit pad in plaats van ze zelf te sluiten. De workflow doet dit: "
             "de review-job heeft contents:read, de resolve-mutatie vereist "
             "contents:write.",
    )
    parser.add_argument(
        "--keep-threads",
        action="store_true",
        help="Laat bestaande review-threads open (standaard worden eigen, "
             "achterhaalde threads gesloten).",
    )
    parser.add_argument("--since", help="ISO-timestamp: alleen comments hierna")
    parser.add_argument("--suggestions-heading", default="PR Code Suggestions",
                        help="heading van de pr-agent /improve-comment (code suggestions)")
    parser.add_argument("--event", default="auto",
                        choices=["auto", "COMMENT", "REQUEST_CHANGES", "APPROVE"])
    parser.add_argument("--commit-sha", help="head commit-sha (default: via API)")
    parser.add_argument(
        "--dedupe-window-minutes",
        type=float,
        default=15.0,
        help="sla een duplicaat-review over als dezelfde head al binnen dit "
        "venster is gereviewed (0 = nooit dedupliceren)",
    )
    parser.add_argument(
        "--dedupe-skipped-file",
        default="",
        help="Schrijf de status-state van de bestaande review (clean|findings|"
             "skipped) naar dit pad wanneer de review als duplicaat wordt "
             "overgeslagen; de workflow houdt de statuscomment daarmee "
             "consistent in plaats van zijn eigen verdict te gebruiken.",
    )
    parser.add_argument("--model", default="",
                        help="model dat deze review maakte (voor de meta-regel)")
    parser.add_argument(
        "--no-review-lock",
        dest="review_lock",
        action="store_false",
        help="Post without the per-head review lock. The lock keeps more than "
             "one run from posting a review for the same (PR, head); turning it "
             "off leaves only the dedupe checks.",
    )
    parser.add_argument("--no-body", action="store_true",
                        help="post alleen comments[], geen review-body")
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not token or not repo:
        print("GITHUB_TOKEN en GITHUB_REPOSITORY zijn verplicht", file=sys.stderr)
        return 2
    # The lock names its owner by run id; Actions sets one on every run.
    run_id = os.environ.get("GITHUB_RUN_ID", "").strip()

    # 1. Review-data: JSON of issue-comment (fallback)
    review_data: dict | None = None
    body = ""
    had_fresh_body = False
    had_stale_comment = False
    review_failure = None
    if args.review_json:
        try:
            review_data = load_review_json(args.review_json)
        except Exception as exc:  # noqa: BLE001
            print(f"kon review-JSON niet laden ({args.review_json}): {exc}",
                  file=sys.stderr)

    if not args.no_body:
        # Body ALTIJD uit de zojuist geplaatste issue-comment halen (pr-agent
        # schrijft de "PR Reviewer Guide"-markdown daar), ongeacht of we ook de
        # JSON hebben. De JSON levert de gestructureerde key-issues (comments[]);
        # de markdown-body komt uit de issue-comment.
        try:
            comments_ = fetch_issue_comments(repo, args.pr_number, token)
            review_failure = find_review_failure(comments_, args.since)

            def _pick(cands, key) -> str:
                return max(cands, key=key).get("body") or ""

            # Eerst de recente comment (>=since) — dit is de "verse" body van
            # deze run. Is er GEEN verse comment (pr-agent postte deze run geen
            # review, bv. lege model-output) en ook geen verse review-JSON, dan
            # is er niets nieuws te posten: we gebruiken de stale comment alleen
            # als er WEL een verse review-JSON is (samenvatting erbij; de echte
            # inhoud komt uit de JSON). "Oude reviews herhalen" (stale body op
            # nieuwe head zonder verse analyse) wordt zo voorkomen — zie 1b.
            recent = [
                c for c in comments_
                if (not args.since or c.get("updated_at", "") >= args.since)
                and args.heading in c.get("body", "")
            ]
            if recent:
                body = _pick(recent, lambda c: c.get("updated_at", ""))
                had_fresh_body = True
            else:
                # GEEN verse review-comment ná since. Dit betekent dat pr-agent
                # deze run GEEN review gepost heeft (bv. lege model-output:
                # "Empty content ... finish_reason: length"). Een stale body van
                # een ÓUDE review op een NIEUWE head posten = "oude reviews
                # herhalen" (misleidend: de verbeterde code staat er niet in).
                # Alleen als we WEL een verse review-JSON hebben heeft zo'n
                # fallback zin (samenvatting erbij, comments uit de JSON). Zonder
                # verse JSON posten we dus NIET (zie 1b. hieronder).
                any_c = [
                    c for c in comments_ if args.heading in c.get("body", "")
                ]
                if any_c:
                    had_stale_comment = True
                    if review_data:
                        body = _pick(any_c, lambda c: c.get("updated_at", ""))
                        print(
                            f"(geen review-guide-comment ná since; fallback naar de "
                            f"meest recente ({any_c[0].get('updated_at','?')}))",
                            file=sys.stderr,
                        )
        except Exception as exc:  # noqa: BLE001
            print(f"kon review-body niet ophalen: {exc}", file=sys.stderr)

    # 2a. Code-suggesties. Twee modi:
    #  - Normaal (2 calls): haal de "PR Code Suggestions"-comment (/improve) op
    #    en zet de ```diff```-blokken om naar ```suggestion```-fences (Apply-knop).
    #  - PR_PIET_SINGLE_CALL=1: er is géén aparte /improve-call; de suggesties
    #    komen als `suggested_fix`-velden in de review-JSON (onze pr-agent-fork
    #    vraagt hierom via pr_reviewer.require_suggested_fix). Die worden in
    #    build_inline_comments() tot fences gewikkeld; /improve-comment ophalen
    #    is dan onnodig (en zou ook niets vinden).
    suggestions_body = ""
    single_call = os.environ.get("PR_PIET_SINGLE_CALL", "").strip().lower() in (
        "1", "true", "yes",
    )
    if single_call:
        print("(single-call-modus: suggesties uit suggested_fix-velden in de "
              "review-JSON)", file=sys.stderr)
    else:
        try:
            comments_ = fetch_issue_comments(repo, args.pr_number, token)
            s_recent = [
                c for c in comments_
                if (not args.since or c.get("updated_at", "") >= args.since)
                and args.suggestions_heading in c.get("body", "")
            ]
            if s_recent:
                suggestions_body = max(
                    s_recent, key=lambda c: c.get("updated_at", "")
                ).get("body") or ""
            else:
                s_any = [
                    c for c in comments_ if args.suggestions_heading in c.get("body", "")
                ]
                if s_any:
                    suggestions_body = max(
                        s_any, key=lambda c: c.get("updated_at", "")
                    ).get("body") or ""
                    print(
                        "(geen suggestions-comment ná since; fallback naar meest recente)",
                        file=sys.stderr,
                    )
        except Exception as exc:  # noqa: BLE001
            print(f"kon /improve-comment niet ophalen: {exc}", file=sys.stderr)

    # 1b. FAAL-SAFE: géén verse analyse deze run, maar er WÉL een stale review
    # bestaat. Dat is het model-falasignaal (bv. lege output: "Empty content ...
    # finish_reason: length"): pr-agent postte deze run geen verse review en er
    # is ook geen verse review-JSON. Een stale body van een oude review als
    # "verse" review op een nieuwe head posten = "oude reviews herhalen"
    # (misleidend). Per harde regel 2 (model-/gateway-fout = rode workflow, geen
    # stille degradatie) faalt de job in dat geval. Zonder enige (zelfs stale)
    # review-comment is er niets mis — dat behandelt de return-0 hieronder.
    if (
        not args.no_body
        and not review_data
        and not had_fresh_body
        and (had_stale_comment or review_failure is not None)
    ):
        detail = (
            f"pr-agent failure comment found at {review_failure}"
            if review_failure is not None
            else "there is an older review"
        )
        print(
            "GEEN verse review deze run: geen review-JSON én geen verse "
            f"review-guide-comment ná --since (model-output leeg/afgekapt?), "
            f"{detail}. Stale fallback NIET gepost — job faalt (rode workflow).",
            file=sys.stderr,
        )
        return 3

    if not review_data and not body:
        # FAAL-SAFE (harde regel 2): het review-commando draaide, maar er is
        # gar niets — geen verse review-JSON, geen verse review-comment, geen
        # stale comment, geen "Failed to review PR"-comment. Een gezonde run
        # levert altijd iets op (review, no-op-review of een failure-comment);
        # dit pad betekent dat pr-agent crashte VÓÓR het posten. Eerder
        # (journal 2026-11-02/03) exittte dit stil met 0: groene run zónder
        # review bij een parse-faal op een éérste review. Nu rood.
        # (De --no-body-modus, niet gebruikt door de workflow, houdt hier het
        # oude gedrag: daar is de afwezigheid van een body by design.)
        if not args.no_body:
            print(
                "GEEN review-signaal uit deze run: geen review-JSON, geen "
                "review-comment, geen failure-comment — pr-agent droeg het "
                "commando uit maar postte niets (crash vóór publish?). "
                "Rode workflow (harde regel 2), geen stille degradatie.",
                file=sys.stderr,
            )
            return 3
        print("(geen review geplaatst: --no-body en geen review-JSON)")
        return 0

    # 2. Inline comments uit de JSON (key-issues, evt. met suggested_fix-fences
    # in single-call-modus) + /improve-suggesties (2-call-modus).
    comment_tier = 2 if is_second_opinion(args.heading) else 1
    comments = (build_inline_comments(review_data, tier=comment_tier)
                if review_data else [])
    # Haal de diff (pad -> toegevoegde regels) op voor de resolvable-filter
    # hieronder (GitHub 422 "Line could not be resolved" anders).
    added_lines: dict = {}
    if comments:
        try:
            added_lines = get_added_lines_per_file(repo, args.pr_number, token)
        except Exception as exc:  # noqa: BLE001
            print(f"kon diff-regels niet ophalen ({exc})", file=sys.stderr)
            added_lines = {}
    if not single_call:
        suggestion_comments = build_suggestion_comments(suggestions_body)
        comments.extend(suggestion_comments)

    # 2b. Filter: alleen threads waarvan de locatie op een TOEGEVOEGDE diff-regel
    # ligt (GitHub 422 "Line could not be resolved" anders). Niet-resolvable
    # threads overslaan, de rest posten — de samenvatting blijft altijd staan.
    if comments:
        try:
            comments, skipped = filter_resolvable_comments(comments, added_lines)
            if skipped:
                print(
                    f"({skipped} inline thread(s) overgeslagen: locatie niet op "
                    f"toegevoegde diff-regel)",
                    file=sys.stderr,
                )
        except Exception as exc:  # noqa: BLE001
            # Kan de diff niet ophalen: behoud de 422-retry als vangnet.
            print(f"kon diff-regels niet ophalen (422-retry blijft actief): {exc}",
                  file=sys.stderr)

    # 3. Event bepalen
    event = args.event
    if event == "auto":
        if review_data is not None:
            # Verdict-gradering uit de review-JSON (zie verdict_from_review):
            # REQUEST_CHANGES alleen bij blokkerende bevindingen (verified-bug
            # of ongetagd); alle hypothetical/backlog/UNCERTAIN -> COMMENT.
            event, n_block, n_nonblock, n_untagged = verdict_from_review(review_data)
            print(
                f"(verdict: {event} — {n_block} verified blocking, {n_nonblock} "
                f"non-blocking, {n_untagged} untagged)",
                file=sys.stderr,
            )
            if n_untagged:
                # Prompt-non-compliance zichtbaar maken i.p.v. stilzwijgend
                # niet-blokkerend behandelen: het label is verplicht.
                print(
                    f"::warning::{n_untagged} finding(s) without a classification "
                    "tag; treated as non-blocking",
                    file=sys.stderr,
                )
        elif comments:
            # 2-call-modus suggesties zonder review-JSON: suggesties zijn geen
            # geverifieerde bugs -> COMMENT (was REQUEST_CHANGES).
            event = "COMMENT"
        elif review_data is None and body:
            # Fallback-route (geen JSON): leid het event af uit de body.
            event = (
                "COMMENT"
                if "no major issues detected" in body.lower()
                else "REQUEST_CHANGES"
            )
        else:
            event = "COMMENT"

    # Defense-in-depth in de gevaarlijke richting: een APPROVE mag nooit samengaan met een
    # blokkerende bevinding. Goedkeuren is niet mergen, maar een groen oordeel op een PR met een
    # geverifieerde bug zou de poort onterecht openzetten.
    if event == "APPROVE":
        verdict_blocking = approve_blocked_by(review_data)
        if verdict_blocking == UNKNOWN_FINDINGS:
            print(
                "geweigerd: APPROVE zonder bruikbare review-JSON (geen "
                "key_issues_to_review) — onbekend is niet schoon",
                file=sys.stderr,
            )
            return 1
        if verdict_blocking:
            print(
                f"geweigerd: APPROVE terwijl de review {verdict_blocking} "
                "bevinding(en) bevat",
                file=sys.stderr,
            )
            return 1

    # 3b. Clean-skip (operator-beleid 2026-09-24): review zonder bevindingen
    # post NIETS. De workflow-cleanup-step ruimt de inhoudsloze guide-comment
    # en persistent-pointers van deze run op; de groene run is het signaal.
    # Een lege review post geen tekst, maar een APPROVE moet wél naar GitHub: anders blijft een
    # oude REQUEST_CHANGES staan (operator-besluit 2026-11-29).
    if is_contentless_review(body, comments, review_data) and event != "APPROVE":
        print(
            "(clean review zonder bevindingen — niets gepost "
            "(operator-beleid 2026-09-24: lege reviews zijn spam)",
            file=sys.stderr,
        )
        return 0

    # 4. Head commit-sha
    commit_sha = args.commit_sha or ""
    if not commit_sha:
        try:
            commit_sha = get_pr_head_sha(repo, args.pr_number, token)
        except Exception as exc:  # noqa: BLE001
            print(f"kon head-sha niet ophalen: {exc}", file=sys.stderr)

    # 4b. Dedup: deze head-SHA al formeel gereviewed? (marker in body of
    # zelfde commit_id + Reviewer Guide) -> niet opnieuw posten.
    #
    # Belangrijk: dedup slaat ALLEEN toe als er géén verse review-data is uit
    # de HUIDIGE run (review_data is None, dus we zouden een fallback-body van
    # een oude issue-comment posten). Komt de review-JSON wél door (een échte
    # nieuwe analyse), dan posten we altijd: een verse review moet een evt.
    # stale review op dezelfde head vervangen (GitHub toont de laatste als de
    # actieve review). Dedup is bedoeld om identieke hertriggers te stoppen,
    # niet om een verse analyse te blokkeren.
    if commit_sha and review_data is None:
        try:
            if already_reviewed(repo, args.pr_number, token, commit_sha):
                print(
                    f"(head {commit_sha[:8]} is al formeel gereviewed én er is "
                    f"geen verse review-JSON uit deze run — geen duplicaat "
                    f"fallback-review gepost)",
                    file=sys.stderr,
                )
                return 0
        except Exception as exc:  # noqa: BLE001
            print(f"kon dedup-check niet uitvoeren ({exc}); ga door", file=sys.stderr)

    # 4b-bis. Dedupe bij een VERSE review-JSON, met tijdvenster.
    #
    # Aanleiding (2026-10-25, caretaker-llamacpp PR #16): een PR-opened
    # auto-review en een /review-comment starten 1 s na elkaar in twee
    # verschillende concurrency-groepen (de caller splitst de groep per
    # event-name, zodat een /review de auto-review niet cancelt). Beide runs
    # postten een identieke formele review op dezelfde head. Binnen het
    # venster is een tweede review op dezelfde head pure ruis; buiten het
    # venster blijft een bewuste her-review mogelijk.
    if commit_sha and review_data is not None and args.dedupe_window_minutes > 0:
        try:
            for rv in find_reviews_for_head(repo, args.pr_number, token, commit_sha):
                age = minutes_since(rv.get("submitted_at") or "")
                # Alleen een ECHT duplicaat overslaan: een review van een ander
                # model op dezelfde head is een bewuste second opinion en moet
                # gewoon kunnen (operator wisselt van model per commando).
                same_model = model_in_body(rv.get("body") or "") == (args.model or "")
                if same_model and age is not None and age <= args.dedupe_window_minutes:
                    _write_dedupe_skip_state(args.dedupe_skipped_file, rv)
                    print(
                        f"(head {commit_sha[:8]} is {age:.1f} min geleden al "
                        f"gereviewed in review {rv.get('id')} — duplicaat "
                        f"overgeslagen; een tweede run op dezelfde head "
                        f"voegt niets toe)",
                        file=sys.stderr,
                    )
                    return 0
        except Exception as exc:  # noqa: BLE001
            print(f"kon dedupe-check niet uitvoeren ({exc}); ga door", file=sys.stderr)

    # 4c. Sobere eigen body (operator-wens 2026-10-03, caretaker PR #12):
    # de candy-look van pr-agent's "PR Reviewer Guide 🔍"-tabel (effort-
    # bolletjes, "key observations", tests/security-rijtjes) verdwijnt uit
    # de formele review; in plaats daarvan een zakelijke samenvatting uit
    # de review-JSON. Zonder JSON (fallback-route, o.a. suggestie-only
    # runs) blijft de bestaande markdown-body staan.
    if review_data is not None:
        # Identiteit uit de verse pr-agent-comment: een incrementele review
        # krijgt de incremental-marker, anders de full-marker (fork-patch #6
        # gebruikt die om het incrementele anker in formele reviews te vinden).
        body = render_review_body(
            review_data, commit_sha, identity_for_body(body, args.heading), args.model,
            dedupe_window_minutes=args.dedupe_window_minutes,
        )

    # 4d. Markers in de review-body zodat latere runs de review herkennen en de
    # tier kunnen toerekenen: de tier staat in de body zelf (niet alleen op de
    # inline comments), want een review zonder inline comments heeft anders geen
    # tier en een tier-1 review zou een tier-2-blokkade verkeerd toekennen.
    body = append_review_markers(body, commit_sha, comment_tier)

    # 4e. Finding-state meesturen zodat de VOLGENDE run de eerdere bevindingen
    # kent (de fork rendert ze in de prompt). Alleen bij een verse review-JSON:
    # een fallback-body herhaalt oude tekst en zou de state vervuilen.
    # Buiten de tak initialiseren: de fallback-route (geen review-JSON) komt
    # hier ook langs, en zonder deze regel knalde de opruiming op een
    # NameError ná het posten van de review (bevinding op #18).
    state: list[dict] = []
    state_ok = False
    if body and review_data is not None:
        try:
            previous_state = latest_findings_state(repo, args.pr_number, token)
            try:
                pr_paths = set(get_added_lines_per_file(repo, args.pr_number, token))
            except Exception:  # noqa: BLE001 - filter is een nice-to-have
                pr_paths = None
            state = build_findings_state(
                [i for i in extract_key_issues(review_data) if isinstance(i, dict)],
                previous_state,
                pr_paths,
            )
            # Deel de bodyruimte: de marker mag alleen wat er nog over is.
            budget = GITHUB_BODY_LIMIT - len(body) - _BODY_HEADROOM
            # Alleen bevoegdheid om op te ruimen als de payload echt een
            # bevindingen-sectie had: een garbage-payload hoort geen threads te
            # mogen sluiten terwijl het verdict die ook niet vertrouwt (#18).
            state_ok = has_findings_section(review_data)
            marker = findings_state_marker(state, max_len=budget)
            if marker:
                body = body.rstrip() + "\n\n" + marker
                persisted = marker.count('"state":"active"') + marker.count('"state":"resolved"')
                print(
                    f"(finding-state: {len(state)} verzameld, {persisted} opgeslagen, "
                    f"marker {len(marker)} tekens)",
                    file=sys.stderr,
                )
            elif state:
                # Niet stil: de state past niet binnen de marker-grens en wordt
                # daarom NIET opgeslagen. Dat mag zichtbaar zijn in de log.
                print(
                    f"::warning::finding-state niet opgeslagen: {len(state)} bevindingen "
                    f"passen niet binnen de resterende bodyruimte ({budget} tekens)",
                    file=sys.stderr,
                )
        except Exception as error:  # noqa: BLE001 - state is een extraatje, nooit fataal
            print(f"::warning::finding-state niet weggeschreven: {error}", file=sys.stderr)

    def _cleanup_threads(posted: dict) -> None:
        """Ruim achterhaalde eigen threads op. Nooit fataal."""
        user = (posted or {}).get("user") or {}
        login = user.get("login") or ""
        if not posted_by_bot(posted):
            print(f"(threads niet opgeruimd: review-posters type is "
                  f"{user.get('type')!r}, geen Bot)", file=sys.stderr)
            return
        # Een stale (niet-verse) body kan de FULL-marker dragen terwijl de run
        # incrementeel was; zonder had_fresh_body zou de poort dan opengaan.
        incremental = review_is_incremental(body or "", had_fresh_body,
                                            flag=args.incremental)
        if not cleanup_allowed(keep_threads=args.keep_threads, state_ok=state_ok,
                               review_is_incremental=incremental):
            print("(threads niet opgeruimd: "
                  f"keep_threads={args.keep_threads} state_ok={state_ok} "
                  f"incremental={incremental})", file=sys.stderr)
            return
        if not args.since:
            print("(threads niet opgeruimd: geen run-starttijd, dus geen "
                  "betrouwbare grens)", file=sys.stderr)
            return
        # De head kan tijdens de modelcall zijn verschoven; dan hoort deze
        # bevindingenset niet bij de threads die we nu zien.
        try:
            current_sha = get_pr_head_sha(repo, args.pr_number, token)
        except Exception as error:  # noqa: BLE001
            print(f"(threads niet opgeruimd: head niet te lezen: {error})",
                  file=sys.stderr)
            return
        if head_moved(commit_sha, current_sha):
            print(f"(threads niet opgeruimd: head verschoof van "
                  f"{(commit_sha or '?')[:8]} naar {(current_sha or '?')[:8]})",
                  file=sys.stderr)
            return
        resolve_superseded_threads(
            repo, args.pr_number, token, state, login,
            self_tier=comment_tier, run_started_at=args.since,
            plan_out=args.resolve_plan_out, reviewed_sha=commit_sha,
        )

    def _dismiss_stale_blocks(posted: dict) -> None:
        """Dismiss earlier own CHANGES_REQUESTED reviews superseded by this one.

        Gated like thread cleanup (`dismissal_allowed`: a full, fresh review;
        incremental/delta-only runs, a fallback body and --keep-threads skip).
        Which blocks it supersedes is decided by the tier filter in
        dismiss_stale_changes_requested(): its own tier only (from the review
        body's pr-piet-review-tier marker, falling back to the inline-comment
        pr-piet-tier markers; unmarked old reviews count as tier 1), so a tier-1
        review never clears a tier-2 block and a tier-2 review clears only
        tier-2 blocks. Never fatal.
        """
        maybe_dismiss_blocks_for_review(
            repo, args.pr_number, token, posted, commit_sha or "", event,
            body=body or "", had_fresh_body=had_fresh_body,
            incremental_flag=args.incremental, keep_threads=args.keep_threads,
            state_ok=state_ok, self_tier=comment_tier,
        )

    # 4f. Review lock (docs/design-review-lock.md): acquired once, before the
    # first POST, and released in the finally below — after the review and on
    # every exit path, including the two fallback POSTs of step 5.
    lock_id: int | None = None
    if args.review_lock and commit_sha and run_id:
        try:
            lock_id = acquire_review_lock(
                repo, args.pr_number, commit_sha, token, run_id
            )
        except Exception as exc:  # noqa: BLE001 - a review always comes first
            print(f"::warning::review-lock not acquired ({exc}); the review "
                  f"continues without a lock", file=sys.stderr)
    elif args.review_lock:
        print("(review-lock skipped: no head sha or GITHUB_RUN_ID)",
              file=sys.stderr)

    try:
        # 4g. The check that closes the race: read the reviews again while this
        # run holds the lock. The previous holder released it only after its
        # review existed, so a duplicate here means another run posted between
        # our dedupe check and now.
        if lock_id is not None:
            try:
                fresh = find_reviews_for_head(
                    repo, args.pr_number, token, commit_sha
                )
                window = (
                    None if review_data is None else args.dedupe_window_minutes
                )
                if not must_post(fresh, commit_sha, args.model, window):
                    review, age = _blocking_review(
                        fresh, commit_sha, args.model, window
                    ) or ({}, None)
                    if age is None:
                        print(f"(head {commit_sha[:8]} is al formeel gereviewed "
                              f"in review {review.get('id')} — duplicaat "
                              f"overgeslagen)", file=sys.stderr)
                    else:
                        print(
                            f"(head {commit_sha[:8]} is {age:.1f} min geleden al "
                            f"gereviewed in review {review.get('id')} — duplicaat "
                            f"overgeslagen; een tweede run op dezelfde head "
                            f"voegt niets toe)",
                            file=sys.stderr,
                        )
                    _write_dedupe_skip_state(args.dedupe_skipped_file, review)
                    return 0
            except Exception as exc:  # noqa: BLE001
                print(f"could not run the dedupe check ({exc}); continuing",
                      file=sys.stderr)

        # 5. POST review
        payload: dict = {"event": event}
        if commit_sha:
            payload["commit_id"] = commit_sha
        if body:
            payload["body"] = body
        if comments:
            payload["comments"] = comments

        try:
            result = _request(
                "POST",
                f"{API}/repos/{repo}/pulls/{args.pr_number}/reviews",
                token,
                payload,
            )
        except RuntimeError as exc:
            # Bij 422 (bv. een inline-locatie niet in de diff) retry zonder
            # comments — de samenvatting blijft dan als formele review staan.
            print(f"review met inline comments mislukt: {exc}", file=sys.stderr)
            # Aparte faalroute: het workflow-token mag in sommige repos geen
            # APPROVE geven ("GitHub Actions is not permitted to approve pull
            # requests"). Zonder terugval zou zo'n run GELIJK eindigen zonder
            # enige review, terwijl de status-thread "no findings" meldt. Dan
            # liever een COMMENT: de review bestaat, alleen het verdict is zwakker.
            if event == "APPROVE" and "not permitted to approve" in str(exc):
                print(
                    "::warning::APPROVE geweigerd door GitHub (workflow-token mag niet "
                    "goedkeuren); teruggevallen op COMMENT. Zet in de repo "
                    "'Allow GitHub Actions to create and approve pull requests' aan "
                    "om de APPROVE-regel te laten werken.",
                    file=sys.stderr,
                )
                try:
                    result = _request(
                        "POST",
                        f"{API}/repos/{repo}/pulls/{args.pr_number}/reviews",
                        token,
                        {"event": "COMMENT", "commit_id": commit_sha or None, "body": body},
                    )
                    print(result.get("html_url", "(geen url)"))
                    print("(APPROVE geweigerd; als COMMENT gepost)", file=sys.stderr)
                    _cleanup_threads(result)
                    _dismiss_stale_blocks(result)
                    return 0
                except RuntimeError as exc_approve:  # noqa: BLE001
                    print(f"terugval op COMMENT mislukte ook: {exc_approve}", file=sys.stderr)
                    return 1
            if comments and body:
                try:
                    result = _request(
                        "POST",
                        f"{API}/repos/{repo}/pulls/{args.pr_number}/reviews",
                        token,
                        {"event": event, "commit_id": commit_sha or None, "body": body},
                    )
                    print(result.get("html_url", "(geen url)"))
                    print("(inline comments overgeslagen: locaties niet in diff)", file=sys.stderr)
                    _cleanup_threads(result)
                    _dismiss_stale_blocks(result)
                    return 0
                except RuntimeError as exc2:  # noqa: BLE001
                    print(f"review zonder comments mislukt ook: {exc2}", file=sys.stderr)
            return 1

        print(result.get("html_url", "(geen url in response)"))
        _cleanup_threads(result)
        _dismiss_stale_blocks(result)
        return 0
    finally:
        if lock_id is not None:
            try:
                release_review_lock(repo, token, lock_id)
                print(f"(review-lock {lock_id} released)", file=sys.stderr)
            except Exception as exc:  # noqa: BLE001 - the review already exists
                print(f"::warning::review-lock {lock_id} not removed ({exc}); "
                      f"a later run on this head reaps it",
                      file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
