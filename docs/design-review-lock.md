# Design: one formal review per `(PR, head)`

Status: proposal, not implemented. Tracking issue: [#23](https://github.com/m0nklabs/pr-piet/issues/23).

## Problem

`scripts/submit_review.py` decides whether to post a formal review with a
check-then-act:

Anchors are quoted code, not bare line numbers: the first version of this table
cited lines that a later merge shifted by 11, which is the same defect this
document is about, one level down.

| step | anchor in `submit_review.py` | line at `040ced8c` |
|---|---|---|
| dedupe check (`find_reviews_for_head` + `same_model` + `age <= --dedupe-window-minutes`) | in `main()`: `if commit_sha and review_data is not None and args.dedupe_window_minutes > 0:` | 1641 |
| `POST /pulls/{n}/reviews` | in `main()`: the first `_request(` whose next line is `"POST"` and whose URL is `f"{API}/repos/{repo}/pulls/{args.pr_number}/reviews"` — the same shape recurs twice below it, in the APPROVE-to-COMMENT fallback and in the retry without inline comments, so the line number is what disambiguates | 1776-1781 (URL on 1778) |

Between them the script renders the body, loads the finding state, fetches
`get_added_lines_per_file` and builds the thread plan. On run
[49217549736](https://github.com/m0nklabs/cryptotrader/actions/runs/49217549736)
the submit step took `05:17:15 → 05:17:21`, so the window is **~6 s**.

Two runs that reach the POST inside that window both observe "no review on this
head" and both post. This is a TOCTOU. Narrowing the window — re-checking right
before the POST — reduces the collision probability but does not remove the
race, so it is not the design chosen here.

## Why the race is reachable

The caller splits the concurrency group per event name, on purpose: an
`issue_comment` `/review` must not cancel the `pull_request` auto-review
(operator decision 2026-08-30, after cancelled runs made a required check fail).
Two runs on the same `(PR, head_sha)` can therefore be alive at once. That is
the same class that produced the original "4 answers to one `/review`" report on
caretaker #16; the two script-level dedupes fixed the sequential case, and the
simultaneous case remains.

It has **never been observed**. The suspected duplicate on 2026-12-14 resolved
into something else entirely: four empty-bodied `COMMENTED` reviews carrying one
thread reply each, posted with a *user* token (an implementer answering review
threads — one `POST /reviews` per reply, which is how GitHub threads replies),
plus a review belonging to a different pull request that had been mixed into the
same list. Per head, PR-Piet has posted at most one review. This design closes a
latent invariant, it does not repair an incident.

## The lock

A hidden marker comment per pull request:

```
<!-- pr-piet-lock:v1 head=<sha> run=<run_id> at=<utc-iso> -->
```

### What the first version of this design got wrong

The first draft claimed that sorting lock comments by id and letting the lowest
one win is enough, because "the decision is a function of the id set alone". That
is false, and PR-Piet's own review of this document caught it:

> If two runs pass the existing dedupe check, A can create its lock, win, post,
> and delete it before B lists comments. B then sees only its own lock and also
> posts. Monotonic IDs do not prevent this because the contenders need not
> observe the same set.

Correct. Lowest-id arbitration resolves a *simultaneous create*, but it does not
serialise anything: the winner releasing its lock before the loser takes its
snapshot makes the loser's snapshot trivially self-serving. Sorting ids only
helps when both contenders can see each other.

### The corrected protocol

The lock has to behave like a mutex with a critical section, not like a token:

1. List lock markers for this head.
2. If a **live** lock exists (its owner run is `queued` or `in_progress`), wait
   with backoff (5 s, 5 times) and re-list. Only the owner may proceed.
3. No live lock: create mine.
4. Re-list. If mine is not the lowest id among the live locks for this head,
   delete mine and go back to step 2. (Lowest-id arbitration is now only a
   tie-breaker for the simultaneous-create case.)
5. **Re-check the review dedupe while holding the lock** — is there already a
   review on this head inside the window? If yes: delete mine, exit 0.
6. Post the review.
7. Delete my lock.

Steps 5–7 are the part that actually closes the race, and the ordering is the
whole point: the lock is released **only after the review exists**. So any run
that acquires the lock afterwards necessarily finds the review in step 5. The
loser of a simultaneous create never posts, because it either loses the id
tie-break or, once it does hold the lock, sees the winner's review.

The two halves are each insufficient. Ordering alone (release before post) lets
both through. Re-checking alone is exactly today's TOCTOU, only narrower. Held
together — check under a lock that is released after the effect — the window
that matters is gone.

### Why the primitive is still the right one

`scripts/upsert_status_comment.py:89` sorts marker comments by id and `:101`
picks the lowest as canonical, in production since 2026-10-25, for a closely
related problem ("bij twee parallelle runs wees de nieuwste-op-`updated_at` elk
naar de comment van de ándere run"). What that code needs is a *stable canonical
choice*; what this design needs is a *mutex*, which is why the id rule here is
demoted to a tie-breaker.

### Crash and cancellation

The lock names its `run_id`, so a later run can resolve it without guessing:

- `GET /actions/runs/{run_id}` → `completed` or `cancelled`, and no review exists
  on that head → the lock is dead; delete it and continue.
- `in_progress` or `queued` → the owner is alive; back off.
- Unresolvable (deleted run) → fall back to age: older than 90 minutes is dead.
  No job in this stack can live that long (the review job cap is 60 minutes).

A cancelled run leaves its lock behind; the next run for that head reaps it. That
is why the lock is scoped per head and not per pull request: a stale lock on an
old head must never block a review of the current one.

A crashed owner is also why the wait in step 2 is bounded: after the retries,
the waiter falls through to the liveness check and reaps the dead lock rather
than blocking forever.

## The alternative that was rejected

A ref-based compare-and-swap is genuinely atomic on the server: `POST
/git/refs` returns `201` to exactly one creator and `422` to the loser, with no
read-back at all. It was rejected on permissions, not on correctness: the review
job processes untrusted pull-request content and holds `contents: read`. A CAS
would need `contents: write` there, widening what a prompt-injection or a
malicious diff could reach — a worse trade than the race it closes.

`refs/` would also need `refs/heads/pr-piet-lock-<sha>` (the API accepts only
`refs/heads/...` and `refs/tags/...`), which puts transient branches in the
repository's branch list.

## Blast radius

| | |
|---|---|
| caller changes | none — no concurrency-key change, no `pr-piet.yml` edit in any repo |
| permissions | none — `review_tier1` already has `issues: write` |
| policy | none — the 15-minute dedupe window stays as a second line of defence |
| API cost | one create, one list and one delete per review; a loser does the same and removes itself |
| size | ~60-80 lines in `submit_review.py`, behind `--no-review-lock` |

The dedupe window is deliberately **not** removed. It covers a different case
(a review already posted by a run that then died) and costs nothing.

## Out of scope

Two runs on **different** heads still both post. That is intended: they review
different code. This design guarantees only "at most one review per
`(PR, head_sha)`".

## Testability

Two pure functions carry the logic, so both are testable without timing:

```python
def lock_holder(comments: list[dict], head: str) -> int | None   # lowest live id
def must_post(reviews: list[dict], head: str, model: str, window_min: int) -> bool
```

The decisive test is the sequence the review described: run A acquires, posts and
releases; run B then acquires and calls `must_post` — which must return `False`
because A's review now exists. That is a deterministic unit test of the invariant,
not a race that has to be reproduced. The crash cases are covered by feeding
`lock_holder` a lock whose run resolves to `cancelled`, and by a lock older than
the age backstop.
