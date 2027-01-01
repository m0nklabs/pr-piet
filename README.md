# PR-Piet 🤖 — org-level PR reviewer voor m0nklabs

Automatische PR-review voor m0nklabs-repos: [The-PR-Agent/pr-agent](https://github.com/The-PR-Agent/pr-agent)
met **tree-sitter + Aider-stijl repo-context** (callers/callees, PageRank),
gerund op de org **self-hosted runners** en via de **guardian-llmprovider-gateway**.
The configured default is `openai/github-copilot/openai/gpt-6.1-sol` (tier 1, closed-weights via the Copilot subscription, since 2027-01-01) via the gateway at `temperature=1.0` (the github-copilot bridge rejects any other temperature while reasoning is active) and per-model `reasoning_effort` (`deepseek-v4.1-flash-1214` = max, `gpt-6.1-sol` = medium, others medium); model overrides follow the
[actor-specific policy](AGENTS.md#harde-regels-nooit-overtreden). No fallback: errors fail the workflow.

```
┌─ doel-repo ───────────────────────────────────────────────────────────┐
│  .github/workflows/pr-piet.yml  (caller: triggers + secrets)          │
│    └─ uses: m0nklabs/pr-piet/.github/workflows/reusable-pr-piet.yml@main
│         ├─ job map          : repo_mapper.py → .pr_piet/context.md    │
│         │                    (géén secrets; tree-sitter + PageRank)    │
│         ├─ job review_tier1 : gpt-6.1-sol + context                 │
│         │                    (artifact_path-injectie), geen fallback  │
│         └─ job review_tier2 : OPTIONEEL: z-ai/glm-5.2 second opinion  │
│                                alleen als tier 1 "geen problemen"     │
└───────────────────────────────────────────────────────────────────────┘
```

## Waarom deze opzet

| Onderdeel | Keuze | Waarom |
|---|---|---|
| Runtime | `m0nklabs/pr-agent@main` (onze fork van The-PR-Agent/pr-agent; patch: conditional `suggested_fix` veld, zie `PR-PIET-PATCH.md` in de fork) | Upstream-compatible + single-call review+suggesties in 1 modelcall; `artifact_path`-input injecteert repo-context natively in de prompts |
| Context | `scripts/repo_mapper.py` (tree-sitter + PageRank) | Aider-stijl: gewijzigde symbolen + callers/callees, gecomprimeerd naar ~4k tokens |
| Security | map-job **zonder secrets**, review-jobs met secrets | PR-code is untrusted; secrets alleen waar pr-agent ze nodig heeft |
| Models | `gpt-6.1-sol` (tier 1, sinds 2027-01-01; `reasoning_effort` per model: 1214 = max, gpt-6.1-sol = medium), `z-ai/glm-5.3` (tier 2) | Tier 1 = Copilot-abonnement via de bridge (closed-weights); was 2026-12-19 t/m 2026-12-31 deepseek-v4.1-flash-1214, daarvoor gpt-6.1-sol en kort glm-5.3-flash (quota-terugval); tier 2 = open-weights |
| Fail-safes | geen `fallback_models`; truncate naar diff-only bij overflow | Model-fouten worden zichtbaar, context-overflow degradeert netjes |
| Publicatie | Formele GitHub review via REST API (Copilot-look) | `submit_review.py` zet de pr-agent JSON-output om naar `POST /pulls/{n}/reviews` met `event` (CHANGES_REQUESTED/COMMENT) + inline comment-threads; de "PR Reviewer Guide"-markdown wordt de review-body |

## Gebruik in een doel-repo

1. Configure the existing PR-Piet review-only gateway key as the target's
   `GUARDIAN_API_KEY` Actions secret (Settings → Secrets and variables → Actions).
   For a **private repository on GitHub Free**, use **New repository secret**:
   [organization-level secrets are unavailable on that plan](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets#creating-secrets-for-an-organization),
   even with `visibility: all`. Organization-secret delivery is valid only when
   the plan and repository access policy allow it; do not assume organization
   membership alone grants access. This is the `pr-piet` review key, **not a
   Semgrep credential**. Never put its value in tracked files, docs or logs.
2. Kopieer [examples/caller-pr-piet.yml](examples/caller-pr-piet.yml) naar
   `.github/workflows/pr-piet.yml` in de doel-repo.
3. Klaar. De workflow reageert op:
   - `pull_request` (opened/reopened/synchronize/ready_for_review) →
     `/describe` + `/review` (tier 1) + `/improve`
   - `issue_comment` → alle pr-agent commando's: `/review`, `/describe`,
     `/improve`, `/ask`, ...
   - Tier 2 (second opinion) draait alleen als tier 1
     "No major issues detected" meldt en `enable_tier2: true`.

### Geïnstalleerd (status 2026-08-26)

De caller staat in alle m0nklabs-repos (m.u.v. `pr-piet` zelf — recursion —
en het lege `caretaker-llama-cpp`) én in de publieke non-fork m0nk111-repos:

| Org | Repos |
|---|---|
| `m0nklabs` (18) | agentic-stack-template, cryptotrader, fridge-cam-firmware, github-action-runners, github-copilot-config, github-loop-platform, guardian-llmprovider-gateway, hungryfoodtool, HydroCodo, keanu-factory, kyberm0nk, market-data, monifuse, nervesplat, NewNexus, oelala, oelala-storage, redacted, Reforger-LLM-Squad, wallets-data (+ llama-cpp-guardian al eerder) |
| `m0nk111` (4, publiek) | agent-forge, agent-forge-test, CouncilOfDicks, template-helper |

**Belangrijk voor m0nk111-repos:** die draaien pas als (a) er self-hosted
runners voor die repos beschikbaar zijn en (b) `GUARDIAN_API_KEY` als
**repo-secret** is gezet (het m0nklabs org-secret geldt niet voor een
persoonlijk account). Zonder runners blijven de jobs queued; zonder secret
faalt de workflow bij de eerste PR.

### Inputs (reusable workflow)

| Input | Default | Omschrijving |
|---|---|---|
| `pr_number` | — (verplicht) | PR-nummer (event payload) |
| `base_branch` | repo default | Basis-branch voor de diff |
| `enable_tier2` | `true` | Tier-2 second opinion aan/uit |
| `model_tier1` | `openai/github-copilot/openai/gpt-6.1-sol` | Tier-1 model via de gateway; sinds 2027-01-01 gpt-6.1-sol via de Copilot-bridge; `reasoning_effort` per model (1214 = max, gpt-6.1-sol = medium); daarvoor `openai/deepseek/deepseek-v4.1-flash-1214` (2026-12-19 t/m 2026-12-31), `openai/z-ai/glm-5.3-flash` (quota-terugval) en `gpt-6.1-sol` |
| `model_tier2` | `openai/z-ai/glm-5.2` | Tier-2 model via gateway |
| `gateway_base_url` | `http://172.17.0.1:11434/v1` | OpenAI-compatibele gateway URL (bereikbaar vanuit docker-container via host-bridge) |
| `auto_describe` / `auto_improve` | `true` / `true` | Auto-tools bij PR-opened |
| `response_language` | `en-US` | Taal van pr-agent output |
| `max_context_tokens` | `4096` | Token-budget repo-map |
| `max_diff_bytes` | `524288` | Max diff-grootte (bytes) die de mapper volledig parseert (tree-sitter); groter → diff-only summary. Sinds 2026-08-30 512 KB (was 100 KB): zware productie-PRs vielen anders in de fail-safe terwijl het volledige AST-path maar ~2 s kost en de token-truncatie bewezen correct is |

## Hoe de repo-context werkt

1. **Job `map`** checkt PR-head uit en draait `scripts/repo_mapper.py`:
   - git diff tussen base en head (3-dot, merge-base)
   - tree-sitter symbolen van gewijzigde bestanden (Python, TypeScript/TSX,
     Go, Rust)
   - call-graph (callers/callees) + lichte PageRank (Aider-stijl)
   - output: `.pr_piet/context.md` (max `max_context_tokens`; bij overflow
     truncate, laatste redmiddel: diff-only summary)
2. **De review-jobs** downloaden het artifact en geven het mee als
   `artifact_path` aan de pr-agent action. De action injecteert de context in
   `extra_instructions` van `/review`, `/describe` en `/improve`.
3. **Fail-safes**: oversized diff (> `max_diff_bytes`, default 524288) →
   diff-only summary; geen wijzigingen → lege context (pr-agent draait
   door); parse-fouten → bestand overgeslagen (nooit crash).

## Lokale test (mapper)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
# in een willekeurige git-repo met een open PR:
.venv/bin/python scripts/repo_mapper.py \
  --repo /pad/naar/repo --base origin/main --head <sha> \
  --output /tmp/context.md --json
```

## Beveiliging & modelbeleid

- **Alleen open-weights**: `STRICT_OPEN_WEIGHTS_ONLY` (deepseek-v4.1-flash-1017,
  z-ai/glm-5.2). Voeg geen closed-weights modellen toe.
- **Geen fallback**: `fallback_models = []` — model-fouten zijn zichtbaar.
- **Secrets**: de gateway-key zit alleen in GitHub Secrets; nooit in deze
  repo. De map-job draait zonder secrets op untrusted PR-code.
- **Modelnamen**: altijd verifiëren tegen de gateway-catalog
  (`/v1/models`); de `openai/`-prefix is verplicht zodat litellm de
  OpenAI-compatibele route via `OPENAI.API_BASE` gebruikt.
- **Config-hiërarchie**: onze `config/.pr_agent.toml` wordt als laagste
  prioriteit gemerged (`PR_AGENT_EXTRA_CONFIG_URL`); een repo-local
  `.pr_agent.toml` in het doel-repo kan hem overriden, workflow-env wint
  altijd.

## Fork-PRs en secrets

De standaard caller triggert op `pull_request`. PR's van forks van buiten de
organisatie krijgen daarvoor standaard **geen secrets en een read-only
GITHUB_TOKEN**: de review-pipeline (die de gateway-key nodig heeft) kan daar
niet op draaien. Dat is bewust — secrets komen nooit in de buurt van
untrusted workflow-uitvoering.

**Status (2026-08-30):** er zijn géén externe fork-PR's in de m0nklabs-repos
(0 van 435 PR's in alle publieke repos; alle menselijke auteurs zijn
org-members, bot-PR's worden geskipt door de caller-guard
`sender.type != 'Bot'`). Bouw de fork-variant pas bij de eerste echte externe
fork-PR (signaal: `head.repo.full_name != github.repository`, of een
menselijke auteur met association `NONE`/`FIRST_TIME_CONTRIBUTOR`).

**Aanpak als het zover is (getest ontwerp, nog niet gebouwd):**

1. Caller: vervang `pull_request` door `pull_request_target` — de
   workflow-file komt altijd uit de base-branch en de review-jobs checken
   nooit PR-code uit (pr-agent is API-only): precies het veilige patroon uit
   de GitHub Security Lab "pwn-request"-richtlijn.
2. Map-job blijft secrets-vrij en checkout `refs/pull/N/head` zoals nu. Let
   op: `actions/checkout` v7 weigert standaard fork-PR-checkouts in
   `pull_request_target`-workflows — pin de map-job checkout op v4 of zet
   bewust `allow-unsafe-pr-checkout: true` in die secrets-vrije job.
3. Review-jobs minten per job een kortlopend token via
   `actions/create-github-app-token@v3` (1 u, revoke in de post-step) met
   fallback op `GITHUB_TOKEN`. Minimale App-permissies:
   `pull_requests: write` (dek formele reviews én PR-comments) +
   `contents: read`/`metadata: read`; `issues: write` als belt-and-braces
   conform de pr-agent App-spec.
4. GitHub App alleen als token-bron (webhooks uit), geïnstalleerd op de
   organisatie; secrets `PR_PIET_APP_CLIENT_ID`/`PR_PIET_APP_PRIVATE_KEY`.
5. E2E eerst op `m0nklabs/pr-piet-test`, pas daarna org-uitrol.
   (`workflow_run` is géén alternatief: pr-agent skipt fork-PR's in die
   handler.)

## Componenten

| Pad | Functie |
|---|---|
| `.github/workflows/reusable-pr-piet.yml` | Reusable workflow: map + tier1 + tier2 |
| `scripts/repo_mapper.py` | Tree-sitter + PageRank repo-map (stdlib + tree-sitter) |
| `scripts/detect_review_clean.py` | Tier-2 poortwachter ("No major issues detected"?) |
| `scripts/submit_review.py` | Converter: pr-agent JSON-output → formele GitHub review (REST API, Copilot-look) |
| `config/.pr_agent.toml` | PR-Agent config (models, budget, extra_instructions) |
| `examples/caller-pr-piet.yml` | Voorbeeld-caller voor doel-repos |
| `AGENTS.md` | Canonieke agent-context (lees dit eerst) |

## Formele GitHub review (Copilot-look)

De tier-1 review wordt óók als **formele pull-request review** gepost via de
GitHub reviews REST API, zodat de PR eruitziet zoals een Copilot-review:

- **state-badge**: `CHANGES_REQUESTED` (key issues gevonden) of `COMMENT`
  (schoon) — ingesteld als `event` op `POST /repos/{o}/{r}/pulls/{n}/reviews`
- **inline comment-threads** op de diff (`path`/`line`/`side`/`body` per key
  issue uit de pr-agent JSON-output)
- **code-suggesties met Apply-knop**: óf de `/improve`-suggesties (standaard
  2-call flow), óf — in `single_call_review`-modus — de `suggested_fix`-velden
  die het model per key-issue meelevert (onze pr-agent-fork). Beide worden
  omgezet naar een ` ```suggestion ``` `-fence (de voorgestelde code), zodat
  GitHub er een "Apply"-knop bij toont — precies zoals Copilot-suggesties.
- **review-body**: de "PR Reviewer Guide"-markdown (uit de issue-comment)

### Twee modi

**Standaard (2 modelcalls):** `/review` + `/improve` → `submit_review.py`
combineert ze in **één** formele review:
1. key-issues (uit de review-JSON) → textuele inline threads
2. `/improve`-suggesties (uit de "PR Code Suggestions"-comment) → ` ```diff ``` `
   blokken omgezet naar ` ```suggestion ``` `-fences → inline threads met
   Apply-knop

```
pr-agent action (github_action_config.enable_output=true,
                 auto_review=true, auto_improve=true)
  ├─ review-JSON → step-output (GITHUB_OUTPUT)
  └─ /improve-suggesties → "PR Code Suggestions ✨"-issue-comment (```diff```-blokken)
submit_review.py (met GITHUB_TOKEN)
  ├─ body uit "PR Reviewer Guide"-comment
  ├─ key-issues uit review-JSON → comments[]
  └─ suggesties uit /improve-comment → ```diff``` → ```suggestion```-fences → comments[]
     → POST /pulls/{n}/reviews { event, body, comments }
formele review: badge + threads (tekst) + threads (Apply-knop)
```

**Single-call (1 modelcall, input `single_call_review: true`):** gebruikt onze
fork `m0nklabs/pr-agent` (upstream The-PR-Agent/pr-agent + `suggested_fix`-patch,
zie `PR-PIET-PATCH.md` in die repo). `auto_improve` wordt uitgezet en
`pr_reviewer.require_suggested_fix=true` vraagt het model in dézelfde
review-call om de exacte vervangingscode per key-issue:

```
pr-agent action (fork, auto_review=true, auto_improve=false,
                 pr_reviewer.require_suggested_fix=true)
  └─ review-JSON → step-output, key_issues_to_review[].suggested_fix
submit_review.py (met GITHUB_TOKEN, PR_PIET_SINGLE_CALL=1)
  ├─ body uit "PR Reviewer Guide"-comment
  └─ key-issues + suggested_fix → textuele thread mét ```suggestion```-fence
     (multi-line fix → multi-line comment) → POST /pulls/{n}/reviews
formele review: badge + threads (tekst + Apply-knop in één)
```

Terugdraaien naar 2 calls: `single_call_review: false` (of weg) in de caller.
Helemaal van de fork af: `uses:` terugzetten naar `the-pr-agent/pr-agent@main`.

> Let op: pr-agent plaatst de review **zowel** als issue-comment (de klassieke
> "PR Reviewer Guide"-tab) **als** (via onze converter) als formele review.
> Dit is bewust voor nu: de issue-comment blijft de bron voor de tier-2
> poortwachter (`detect_review_clean.py`).

**Dedup-gedrag (belangrijk):** de formele review draagt een marker
`<!-- pr-piet-review:v1 head=<sha> -->` in de body. De converter blokkeert een
tweede formele review op dezelfde head **alleen** als er géén verse review-JSON
uit de huidige run komt (dus bij een fallback naar een oude issue-comment-body)
— dat voorkomt identieke fallback-hertriggers. Komt de verse review-JSON wél
door (échte nieuwe analyse), dan wordt er altijd gepost: een verse review moet
een evt. stale review op dezelfde head vervangen (GitHub toont de laatste als
de actieve review-badge).

**Grote PR's → modelruimte:** op omvangrijke PR's kan een enkele modelcall
>5 min duren. Zonder ruime timeout kapt pr-agent het model af
(`finish_reason: length` + lege content) en post hij niets of een stale
fallback. Zie de sectie "Modelruimte & timeouts" hieronder voor de tunables.

Geverifieerd (2026-08-26, guardian-llmprovider-gateway):
- PR #4 (met bugs) → formele review `CHANGES_REQUESTED` + 2 inline threads
  op de diff (timing-leak, missing guard) + volle body.
- PR #5 (schoon) → formele review `COMMENTED` + body, 0 inline threads,
  tier 2 draaide.
- PR #6 (bug + /improve) → formele review + key-issues threads **plus**
  suggestie-threads met ` ```suggestion ``` `-fence (Apply-knop).
> De GitHub REST API noemt de `COMMENT`-event-state `COMMENTED` in responses.

## Modelruimte & timeouts

Op omvangrijke PR's (tientallen bestanden, ticket-compliance met de
masterplan-body, repo-map met duizenden symbolen) kan een enkele modelcall
langer dan 5 min duren. Als `ai_timeout` te krap staat, kapt pr-agent het
model af terwijl het nog bezig is → `finish_reason: length` + lege content en
géén review (of een stale fallback-body).

- `config.ai_timeout` = **900** (15 min per call), in `config/.pr_agent.toml`
  én de workflow-env (`config.ai_timeout` in `reusable-pr-piet.yml`, tier 1 en
  tier 2 — de env overschrijft de toml, dus beide consistent houden).
- Grens van de gateway: deepseek-provider `timeout_seconds: 1200` (20 min)
  in `providers.settings.yaml` — 900 past er ruim binnen. Verhoog `ai_timeout`
  nooit boven de provider-cap, anders kapt de gateway eerst af.
- `max_model_tokens` (output-cap) op 64000 laten staan; verlagen kneep het
  model juist (ramde tegen de cap aan op grote PRs).
