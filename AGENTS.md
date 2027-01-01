# AGENTS.md — instructies voor AI-agents in deze repo (m0nklabs)

Dit bestand is de canonieke context voor agents die aan PR-Piet werken.
Lees het VOORDAT je iets wijzigt.

## Wat dit is

PR-Piet is de **org-level PR-reviewer** van m0nklabs: een reusable GitHub
Actions workflow die [The-PR-Agent/pr-agent](https://github.com/The-PR-Agent/pr-agent)
draait op de org self-hosted runners (`ai-kvm2`), met extra repo-context die
een tree-sitter-mapper (Aider-stijl) per PR bouwt. Alle modelcalls gaan via
de **guardian-llmprovider-gateway** op dezelfde host.

Andere m0nklabs-repos gebruiken PR-Piet via:
`uses: m0nklabs/pr-piet/.github/workflows/reusable-pr-piet.yml@main`
(zie `examples/caller-pr-piet.yml`).

## Harde regels (nooit overtreden)

0. **Delegeer wachten & herbewerking aan subagents.** Lange GitHub Actions
   runs, poll-loops (`sleep`/job-wachten), status-controles en logs-grep zijn
   subagent-werk (`subagent` met `run_in_background: true`), NIET werk voor
   de hoofd-agent. De hoofd-agent start delegaties parallel en doet andere
   productieve stappen; poll niet in de hoofd-context. (Zie ook de
   dsh-richtlijn over achtergrond-jobs: nooit busy-pollen in de hoofdlus.)
1. **Modelbeleid — de poort hangt af van WIE het vraagt** (operator-besluit
   2026-10-26: "alles wat guardian serveert is allowed voor @m0nk111").
   - **Tier-1 default = `openai/github-copilot/openai/gpt-6.1-sol`** sinds
     2027-01-01 (operator-besluit na de Copilot-quota-reset van die datum;
     closed-weights via het Copilot-abonnement, `temperature=1` via de bridge,
     `reasoning_effort=medium`). **Effort per model** (operator-besluit
     2026-12-19: "sol moet altijd op medium draaien, 1214 altijd op max"):
     `parse_review_command.py` emit
     `reasoning_effort` model-afhankelijk — `max` voor
     `deepseek-v4.1-flash-1214`, `medium` voor `gpt-6.1-sol` en `medium`
     voor de rest; de workflow zet
     `config.reasoning_effort: ${{ steps.model.outputs.reasoning_effort }}`
     in beide tiers, dus ook een `/review=<model>`-override krijgt de
     bijpassende effort. **Historie:** van 2026-12-19 t/m 2026-12-31 was de
     default `openai/deepseek/deepseek-v4.1-flash-1214` op `max` effort
     (open-weights via de gateway; de parser zette `temperature=1` volgens de
     officiële DeepSeek-sampling-aanbeveling). Die faalde op grote PR's
     herhaaldelijk met `finish_reason: length` + lege content of
     niet-parseerbare YAML (oelala #406: 7 mislukte runs op één dag, ~210
     runner-minuten), reden voor de terugkeer naar gpt-6.1-sol. Op 2026-12-19
     viel tier-1 eerst kort terug op
     `openai/z-ai/glm-5.3-flash` omdat de Copilot-maandquota op 2026-12-18
     opnieuw uitgeput raakte (elke review `HTTP 402 quota_exceeded`, reset
     2027-01-01); van 2026-12-01 t/m 2026-12-18 stond hier
     `openai/github-copilot/openai/gpt-6.1-sol`, en van 2026-11-24 t/m
     2026-12-01 `glm-5.3-flash` (zelfde oorzaak). Wisselen gebeurt met
     `model_tier1` → `openai/github-copilot/openai/gpt-6.1-sol`,
     `model_tier1_label` → `gpt-6.1-sol`; `override=true` en `temperature=1`
     volgen automatisch uit de route.
     Tier-2 blijft `openai/z-ai/glm-5.3` (open-weights). De default staat in de
     reusable workflow (`model_tier1` + cosmetische `model_tier1_label`); geen
     enkele caller overschrijft hem, dus één wijziging werkt org-breed —
     inclusief de automatische reviews in alle 64 callers.
   - **Override-poort voor andere actoren: alleen open-weights**, via
     `config/models.allowed.yaml` (de allowlist gate't overschrijvingen, niet
     de default).
   - **@m0nk111 mag élk model uit de live gateway-catalogus** gebruiken
     (`GET /v1/models`, 276 ids) via `/review=<model>`. Validatie is dynamisch,
     dus nooit stale; een onbekend id faalt nog steeds hard (exit 3).
   - **Route-voorkeur bij een bare id** (`ROUTE_PRIORITY` in
     `parse_review_command.py`): lokaal (`ai-kvm2-local/`, gratis) →
     `github-copilot/` (Copilot-abonnement) → `openrouter/`, `groq/`,
     `nvidia/`, `openai/` (per-token betaald). De gekozen route staat in het
     log én in de review-body, dus de billing-pad is altijd zichtbaar.
   - **Temperatuur beweegt mee met de route**: de github-copilot-bridge
     weigert alles behalve `temperature=1` zolang reasoning actief is
     (gemeten 2026-10-26 op gpt-6.1-sol); `deepseek-v4.1-flash-1214` krijgt
     `temperature=1` volgens de officiële DeepSeek-sampling-aanbeveling
     (temperature 1.0, top_p 1.0 — pr-agent stuurt geen top_p, dus de
     provider-default 1.0 geldt). De parser emit `temperature=1` voor die
     twee gevallen en `0.2` elders.
   - **Reasoning-effort is per model**, niet per tier (operator-besluit
     2026-12-19): `deepseek-v4.1-flash-1214` = `max`, `gpt-6.1-sol` =
     `medium` (pr-agent's default waar de vroegere tier-1-default op liep),
     overige modellen = `medium`. De parser emit het model-afhankelijk, zodat
     terugwisselen naar gpt-6.1-sol automatisch medium geeft.
2. **GEEN fallback_models.** Een model- of gateway-fout moet een rode
   workflow zijn, geen stille degradatie. `fallback_models = []` blijft leeg.
3. **No secret values in this repository.** `GUARDIAN_API_KEY` is the existing
   PR-Piet review-only gateway key, not a Semgrep credential. Store its value
   only in GitHub Actions Secrets / local env, never in tracked files;
   `.env` files remain gitignored. Private targets on GitHub Free require a
   **repository-level** secret: organization secrets are unavailable even with
   `visibility: all`. Use an organization secret only when the plan and its
   access policy permit it. Follow the [target-repository setup](README.md#gebruik-in-een-doel-repo)
   and [GitHub's plan restriction](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets#creating-secrets-for-an-organization).
4. **De map-job heeft géén secrets.** Job `map` draait de tree-sitter mapper
   op PR-code (untrusted) met alleen `contents: read`. Secrets zitten alleen
   in `review_tier1`/`review_tier2`. Nooit secrets naar de map-job brengen.
5. **Modelnamen komen uit de gateway-catalog, niet uit aannames.** Controleer
   altijd `config/models.cloud.overrides.yaml` en `/v1/models` van de gateway
   (Bearer-key) voordat je een model toevoegt. De `openai/`-prefix in model-
   namen is verplicht: die dwingt litellm naar de OpenAI-compatibele route
   (`OPENAI.API_BASE`) via de gateway.
6. **Repo-context via artifact_path, niet via extra_instructions.** De action
   injecteert `.pr_piet/context.md` natively via `artifact_path`. Gebruik geen
   `file://`-constructies — die bestaan niet in pr-agent.
7. **Deze repo moet publiek blijven** — anders werken cross-repo `uses:`
   vanuit andere m0nklabs-repos niet.
8. **The reviewer workflow approves a finding-free review, and never merges.**
   Operator decision 2026-11-29 (option A): a review with **no findings at all**
   is submitted as `APPROVE`; a review that carries only non-blocking findings
   — `[hypothetical]`, `[backlog]` or an untagged finding, which the grader has
   counted as non-blocking since 2026-11-02 — stays `COMMENT`; only a
   `[verified-bug]` produces `REQUEST_CHANGES`. The reason is mechanical: the bot never approved and the
   ruleset does not dismiss reviews on push, so one `CHANGES_REQUESTED` on an
   earlier commit blocked a pull request forever, even after every finding was
   fixed and the new head reviewed clean. Approving is not merging — this
   workflow never calls the merge API and `required_approving_review_count` is
   zero, so the approval only opens the gate for a human or an authorized agent
   that merges deliberately. Keep PR-Agent's own `auto_approve()` /
   `enable_auto_approve` disabled and `commitable_code_suggestions = false`.
   Human-gated areas retain their explicit approval requirements.
   **Superseding the bot's own stale block (2026-12-27).** GitHub keeps an
   `CHANGES_REQUESTED` review blocking a pull request whatever later `COMMENT`
   reviews say, and the rulesets here do not dismiss reviews on push: a PR whose
   later reviews carry only non-blocking findings (COMMENT, never APPROVE) could
   stay `CHANGES_REQUESTED`/`BLOCKED` forever (oelala #292: five
   non-blocking-only reviews on the current head, an older block still set).
   After posting a review on the current head with no blocking findings (event
   `COMMENT` or `APPROVE`), `scripts/submit_review.py` now dismisses the bot's
   own earlier `CHANGES_REQUESTED` reviews (same bot account as the new review,
   id older than the new review, message names the superseding review, via
   `PUT .../reviews/{id}/dismissals`). Only a full, fresh review supersedes a
   block (`dismissal_allowed` mirrors `cleanup_allowed`): an incremental/
   delta-only run, a fallback body (`state_ok` false) or `--keep-threads` skips
   the dismissal, and only blocks of the SAME tier are dismissed: the tier is
   the standalone, last `<!-- pr-piet-review-tier:N -->` line of the review body
   (a finding quoting the marker inline does not count), falling back to the
   `pr-piet-tier` markers on the review's inline comments for older reviews;
   unmarked old reviews = tier 1. Only a review carrying PR-Piet's own
   `<!-- pr-piet-review:v1 head=<sha> -->` marker can be superseded at all
   (another workflow shares the `github-actions[bot]` login). So a tier-2 second
   opinion supersedes only tier-2 blocks and a tier-1 review never clears a
   tier-2 block. A `REQUEST_CHANGES` verdict or a moved head skips it too; human
   reviews are never touched.
9. **PR-Piet draagt geen productcode bij aan doel-repos** (gecorrigeerd
   2026-11-07; de oude tekst verbood élke commit in doel-repos en sprak
   daarmee de eigen Phase-3-status tegen, waarin de caller in 49/49 repo's is
   geïnstalleerd).
   - **Verboden in doel-repos:** feature-werk, bugfixes, refactors, test-PR's
     buiten de sandbox, en het openen van een PR namens een project. PR-Piet
     past daar nooit code toe en opent er nooit een PR voor projectwerk.
   - **Toegestaan en verwacht — de installatie-oppervlakte van de stack:**
     de caller-workflow (`.github/workflows/pr-piet.yml`), het repo-secret
     `GUARDIAN_API_KEY`, en documentatie over de reviewer zelf. Dat zijn
     bestanden die per definitie in het doel-repo moeten staan; zonder die
     installatie bestaat de stack niet. Dit is stackbeheer, geen
     projectbijdrage. Geldt ook voor het later bijwerken van een caller.
   - **Test-PR's** blijven strikt in een toegewijde sandbox-repo (bv.
     `m0nklabs/pr-piet-test`), nooit in productie-repos. Daar mag PR-Piet wél
     committen (testmateriaal); na de verificatie wordt de PR gesloten, niet
     gemerged.
   - **Suggesties blijven suggesties** (` ```suggestion ``` `-fence + Apply-knop
     voor de mens); de reviewer past zelf nooit code toe in project-repos.

## Architectuur

```
doel-repo/.github/workflows/pr-piet.yml (caller: triggers + secrets)
  └─ m0nklabs/pr-piet/.github/workflows/reusable-pr-piet.yml
       ├─ job map          : checkout PR-head, scripts/repo_mapper.py
       │                    (tree-sitter symbols + PageRank) -> .pr_piet/context.md
       │                    → upload-artifact (geen secrets in deze job)
       ├─ job review_tier1 : m0nklabs/pr-agent@main (ONZE FORK van
       │                    The-PR-Agent/pr-agent; patch: conditional
       │                    suggested_fix veld, zie PR-PIET-PATCH.md daar)
       │                    met artifact_path=.pr_piet/context.md,
       │                    model=<inputs.model_tier1> (default openai/github-copilot/openai/gpt-6.1-sol; effort per model: 1214=max, gpt-6.1-sol=medium),
       │                    (zie harde regel 1)
       │                    fallback_models=[], OPENAI.API_BASE=gateway
       │                    → detect_review_clean.py (tier1_clean output)
       └─ job review_tier2 : alleen als enable_tier2 && tier1_clean
                             model=openai/z-ai/glm-5.3, zelfde artifact
```

Config-hiërarchie voor pr-agent (laag → hoog):
`built-in defaults` → extra config (`config/.pr_agent.toml`) → repo-local
`.pr_agent.toml` (doel-repo, indien aanwezig) → workflow-env (`config.model`,
`OPENAI.KEY`, ...).

**LET OP (bewezen 2026-11-02/03):** de env-var `PR_AGENT_EXTRA_CONFIG_URL`
werkt NIET in de Action-route — alleen `cli.py` zet `CONFIG.EXTRA_CONFIG_URL`,
de runner nooit. Zonder `config.extra_config_url` in de step-env is ons hele
`config/.pr_agent.toml` inert (dat was maanden zo: `extra_instructions` leeg,
`num_max_findings` 3). Beide tiers zetten die env nu expliciet. `review_heading`
staat bewust NIET in de gedeelde toml maar per tier in de workflow, en
`submit_review.py --heading` krijgt dezelfde string — daar zoekt het script de
pr-agent-comment op terug.

## Belangrijke feiten (geverifieerd, niet opnieuw uitzoeken)

- **The-PR-Agent/pr-agent is een andere repo dan qodo-ai/pr-agent.** Deze
  stack gebruikt The-PR-Agent (open-source, actief; de repo van de officiële
  marketplace action `the-pr-agent/pr-agent@main`).
- **De action leest `OPENAI_KEY`** (runner: `github_action_runner.py`), niet
  `OPENAI__KEY`. De api_base gaat via `OPENAI.API_BASE` env.
- **Vanuit docker-containers (pr-agent action) is de gateway bereikbaar op
  `http://172.17.0.1:11434/v1`** (docker bridge → host nginx plain-HTTP,
  geverifieerd 2026-08-26 met HTTP 200). `127.0.0.1:11436` is host-loopback
  only en werkt niet vanuit een container.
- **`extra_instructions` is een inline string** — geen file://-mechanisme.
  De `artifact_path`-input van de action injecteert een bestand in
  `extra_instructions` van pr_reviewer/pr_description/pr_code_suggestions.
- **Tier-2 poortwachter-marker:** pr-agent schrijft exact
  `No major issues detected` in de review-comment als er geen key issues
  zijn (`scripts/detect_review_clean.py` matcht case-insensitief).
- **Review-comment heading is hardcoded** in de nieuwe "Reviewer Guide"-stijl:
  `## PR Reviewer Guide 🔍` (pr_agent/algo/utils.py `PRReviewHeader`). De
  `pr_reviewer.review_heading`-setting werkt alleen in de klassieke stijl;
  de tier-detectie matcht daarom op de vaste header "PR Reviewer Guide".
- **Formele GitHub review (Copilot-look):** `scripts/submit_review.py` zet de
  pr-agent review-JSON om naar `POST /pulls/{n}/reviews` met `event` +
  `comments[]` (inline threads). De review-JSON komt **wel** door via
  `github_action_config.enable_output=true` (GITHUB_OUTPUT werkt ook vanuit
  de docker action — geverifieerd 2026-08-26 op PR #4
  guardian-llmprovider-gateway: `CHANGES_REQUESTED` + body + 2 inline
  threads). De markdown-body wordt altijd uit de zojuist geplaatste
  issue-comment gehaald (pr-agent post die sowieso).
  **Combined-flow (PR #6, 2026-08-26):** `/review` + `/improve` worden
  gecombineerd in één formele review. De `/improve`-suggesties (uit de
  "PR Code Suggestions ✨"-issue-comment) worden als ` ```diff ``` `-blokken
  gepost; `submit_review.py` zet die om naar ` ```suggestion ``` `-fences
  (de voorgestelde code) zodat GitHub een "Apply"-knop toont, zoals
  Copilot-suggesties. Belangrijk: bij `commitable_code_suggestions=false`
  (onze harde regel 8) post pr-agent de suggesties ALLEEN als issue-comment,
  niet inline — onze converter hergebruikt die comment en plaatst ze inline
  mét Apply-knop via de reviews REST API.
- **Inline threads vereisen een toegevoegde diff-regel (GitHub 422).** De
  reviews REST API kan alleen comments plaatsen op `line` (side RIGHT) die in
  de PR-diff staat als toegevoegde regel (`+`). Een key-issue op een
  pure-deletie/context-regel (bv. `scripts/_paths.py` regel 1 in PR #2, diff
  was `@@ -6,4 +6,3 @@` pure deletie) faalt met 422 "Line could not be
  resolved", waardoor de héle inline-set werd gedropt. `submit_review.py`
  bouwt daarom via `GET /pulls/{n}/files`+patch-hunks de set toegevoegde
  regels per bestand (`get_added_lines_per_file`) en filtert niet-resolvable
  threads (skip) — de samenvatting blijft altijd als formele review staan.
  Dit is inherent aan de GitHub API, niet te omzeilen met lijn-nummering.
  **Grote bestanden zonder patch (2026-12-24):** GitHub laat `patch` weg
  (`has_patch: false`) bij een grote diff, maar de reviews API resolveert
  inline comments op die regels wél (gemeten op pr-piet-test#53: regel 100 en
  6000 geaccepteerd). Voor een `added` bestand telt daarom elke regel
  1..`additions` als toegevoegd (`get_added_lines_per_file`); een patchless
  `modified` bestand blijft geskipt (zonder patch geen onderscheid tussen
  toegevoegde en contextregels → 422-guard). Bewezen op oelala #292: het
  ontbreken van inline threads op `scripts/audit_legacy_references.py` (6349
  regels, `added`) maakte reply+resolve onmogelijk tot deze fix.
- **Dedup heeft TWEE paden (gecorrigeerd 2026-11-08; de oude tekst hier
  beweerde dat dedup alléén fallback-reviews raakt, wat de code tegenspreekt).**
  1. **Fallback-pad** (`review_data is None`): geen verse JSON, dus we zouden
     een fallback-body van een oude issue-comment posten. `already_reviewed()`
     (marker `<!-- pr-piet-review:v1 head=<sha> -->` of zelfde commit_id +
     Reviewer Guide-heading) blokkeert dat — **geen tijdvenster**.
  2. **Verse-JSON-pad** (`review_data is not None`): dedupe mét
     `--dedupe-window-minutes` (default 15), en alléén bij **hetzelfde model**
     op **dezelfde head** (zie 4b-bis, caretaker #16). Een ander model op
     dezelfde head is een bewuste second opinion en post gewoon.
  Gevolg voor verifiëren: een hertrigger op dezelfde head binnen 15 min met
  hetzelfde model wordt overgeslagen **vóór** de body gerenderd wordt, dus
  zo'n run levert geen bewijs op (waargenomen 2026-11-08, lastsync #6: run
  groen, geen nieuwe review, de oude review bleef staan). Wil je een nieuwe
  body zien: push een nieuwe head, wacht het venster uit, of wissel van model.
- **Modelruimte: `ai_timeout = 900` (15 min/call).** Op omvangrijke PR's
  (tientallen bestanden + ticket-compliance-body + repo-map met duizenden
  symbolen) duurt een enkele modelcall >5 min; met `ai_timeout=300` kapte
  pr-agent het model af (finish_reason length + lege content) → geen review
  of stale fallback. 900s past ruim binnen de gateway deepseek-provider-cap
  (1200s in `providers.settings.yaml`). Deze timeout staat in
  `config/.pr_agent.toml` én de workflow-env (`config.ai_timeout`, tier 1 én
  2 — de env overschrijft de toml, dus beide consistent houden). Verhoog
  nooit boven de provider-cap.
- **Single-call mode (via pr-agent-fork): 1 modelcall i.p.v. 2 voor review+suggesties.**
  Standaard draait de combined-flow `/review` + `/improve` = **2** modelcalls per PR.
  Met de input `single_call_review: true` (default `false`) draait er **1** call:
  de action gebruikt onze fork **`m0nklabs/pr-agent`** (= upstream `The-PR-Agent/pr-agent`
  + patch, zie `PR-PIET-PATCH.md` in die repo) die met
  `pr_reviewer.require_suggested_fix=true` het model per key-issue om de **exacte
  vervangingscode** vraagt (`suggested_fix`, voor `start_line..end_line`). Dat veld
  stroomt via `github_action_config.enable_output` in de review-JSON, en
  `submit_review.py` wikkelt het in een ` ```suggestion ``` `-fence (Apply-knop) in de
  formele review; multi-line fixes worden multi-line comments (`start_line`+`line`).
  Eerste poging (losse ````diff```-blokken in de review-body vragen via context.md)
  faalde: het model volgt het vaste reviewer-schema, geen diff-blokken — vandaar de
  fork. **Terugdraaien (2 stappen, onafhankelijk):** (1) zet `single_call_review` weer
  op `false` (caller-input) → 2-call gedrag; (2) wil je helemaal van de fork af: zet
  `uses:` in de workflow terug naar `the-pr-agent/pr-agent@main`. Default blijft `false`.
- **Copilot-stijl: onzekere bevinding → wél een best-effort `suggested_fix` (fork
  `1181155`/`3682dc6`, 2026-08-28).** Aanleiding: PR #8 (guardian-llmprovider-gateway)
  leverde een key-issue met een **lege** `suggested_fix` (géén Apply-knop) omdat de
  prompt het model toestond "empty string" te gebruiken bij onzekerheid. De fork-prompt
  is nu zo bijgesteld dat het model ALTIJD een concrete best-effort fix geeft, óók voor
  een mogelijke/onzekere bevinding, én de bevinding markeert met `UNCERTAIN:`/`not
  verified` in `issue_content` (Copilot-gedrag). E2E-bewezen op `m0nklabs/pr-piet-test`:
  een bevinding krijgt nu wél een gevulde `suggested_fix` → inline ` ```suggestion ``` `-fence
  mét Apply-knop. **Bekende beperking (geverifieerd):** deepseek-v4-flash-0731 zet de
  `UNCERTAIN:`-markering niet consequent in de output — de twijfel staat intern in de
  reasoning, maar drukt zelden door naar `issue_content`. De best-effort-fix-kant werkt;
  de onzekerheids-vlag niet betrouwbaar (herschrijf niet: dit is modelgedrag, geen
  fork-prompt-bug).
- **VALKUIL pr-agent-fork: upstream action.yaml bouwt NIET from source.** De upstream
  `action.yaml` verwijst naar `Dockerfile.github_action_dockerhub`, en dat bestand is
  alleen `FROM pragent/pr-agent:github_action` — een **prebuilt upstream-image van
  Docker Hub**. Broncode-wijzigingen in een fork komen dan NOOIT in de container: de
  env-var (bv. `pr_reviewer.require_suggested_fix`) landt wél in dynaconf-settings
  (zichtbaar in de "Relevant configs"-debug-dump), maar het draaiende pr_agent-pakket
  en de prompts zijn upstream — het veld staat niet in de gerenderde prompt en het
  model ziet het nooit. Onze fork zet daarom `action.yaml → image:
  'Dockerfile.github_action'` (from-source, `ADD pr_agent pr_agent`). Diagnose-tip:
  grep de job-log op `class KeyIssuesComponentLink` — als `suggested_fix` ontbreekt in
  de gerenderde prompt, draait er upstream-code in de container.
- **Synchronize-events (push op open PR) zijn géén auto-actions.** pr-agent's
  `pr_actions` = `[opened, reopened, ready_for_review, review_requested]`; een
  `synchronize`-event zonder meer wordt geskipt met "Skipping action: synchronize"
  (geen modelcall), waarna de submit-step een **fallback-body van de vorige review
  herpost op de nieuwe head** (stale inhoud, misleidend). Fix in de workflow (beide
  tiers): `github_action_config.handle_push_trigger: "true"` +
  `github_action_config.push_commands` (tier 1: `["/review"]` in single-call, anders
  `["/review", "/improve"]`; tier 2: `["/review"]`). Push-door-Bot en merge-commits
  worden door pr-agent zelf genegeerd (default `ignore_*`-settings).
- **FAAL-SAFE tegen "oude reviews herhalen" (2026-08-29, caretaker PR #5).** Als
  de model-call niets oplevert (pr-agent logt bv. `Empty content in model response
  (finish_reason: length)` en post geen verse review-comment), dan is er géén verse
  review-JSON én géén verse (>= since) review-guide-comment én wél een oudere
  review. `submit_review.py` herpost die stale body dan NIET als verse review op de
  nieuwe head (dat was "oude reviews herhalen": de herhaalde reviews op caretaker
  PR #5 waren byte-identiek aan de vorige zodat de "verbeterde code" ontbrak).
  In plaats daarvan `return 3` → de workflow wordt ROOD (harde regel 2: model-fout
  = rode workflow, geen stille degradatie). Implementatie: `had_fresh_body` /
  `had_stale_comment` flags; de stale-fallback-body wordt alleen gebruikt als er
  WÉL een verse review-JSON is (dan is de JSON de bron van de inline-comments en
  is zo'n fallback zinnig). Overige exit-codes (1/2: GitHub API-fout op inline
  comments) blijven niet-fataal zoals voorheen.
- **Review-proces-beleid (2026-08-30, advies naar aanleiding van
  guardian-llmprovider-gateway PR #12: 34 bot-reviews / 100+ threads in 13 uur,
  herhaaldelijk weerlegde bevindingen, merge-state UNSTABLE).** Vier veranderingen:
  1. **Incrementele push-review**: `push_commands` = `["/review -i"]` (single-call)
     — een push reviewt alleen de commits sinds de laatste gereviewde head.
     Bewezen in de fork-code: `PRReviewer.parse_incremental` pakt `args[0]=="-i"`;
     `_can_run_incremental_review` valt terug naar FULL review als er geen
     review-marker is (`commits_range None → is_incremental=False`); de
     threshold-defaults zijn 0/0 en blokkeren nooit; `-i` passeert
     `CliArgs.validate_user_args` (die checkt alleen `--`-args). Full review
     blijft: auto-review op opened + menselijke `/review`. Tier 2 blijft bewust
     FULL (een second opinion moet de hele PR zien).
  2. **Verdict-gradering** (`submit_review.py verdict_from_review`):
     REQUEST_CHANGES alleen bij een [verified-bug]; alle [hypothetical]/
       [backlog]/"UNCERTAIN:"-content en ongetagde bevindingen → COMMENT
       (ongetagd sinds 2026-11-02 niet-blokkerend; het aantal wordt gelogd).
       Een review zonder énige bevinding is APPROVE (operator-besluit
       2026-11-29, optie A) — de bot keurt goed, maar merget nooit. E2E 2026-08-30 (pr-piet-test PR #7): deepseek gaf in
     ronde 1 een ongetagde bevinding (`Possible Bug`) — gradering greep
     correct in via de conservatieve default (CHANGES_REQUESTED); ronde 2
     leverde een echte incrementele review (`## Incremental PR Reviewer
     Guide`, identity `<!-- pr-agent:review:incremental -->`) met verse
     analyse op de nieuwe head. Let op: de incrementele body-header luidt
     "Review for commits since previous PR-Agent review starting from
     commit …", niet "Review updated until commit".
  3. **Prompt-classificatie + dedupe** (`config/.pr_agent.toml`
     [pr_reviewer].extra_instructions): elke key-issue header begint met
     [verified-bug]/[hypothetical]/[backlog]; herhaal geen bevinding die in een
     bestaande thread al met bewijs is weerlegd; orden op impact. Bewezen: de
     artifact (repo-map) wordt geAPPEND aan extra_instructions
     (`github_action_runner.py`: `extra_instructions + separator +
     artifact_text`), dus toml-instructies en artifact-context coëxisteren.
  4. **Concurrency/timeout**: review-jobs 30→60 min (grote diffs liepen tegen
     de 30-min-jobcap); caller-template splitst de concurrency-group per
     event-name zodat een `/review`-comment de lopende pull_request-auto-review
     niet meer cancelt (gecancelde run = gefaalde required check = UNSTABLE).
     Bestaande callers (49 repos) kunnen dat overnemen bij hun volgende
     caller-update — niet geforceerd.
- **Antwoord-contract voor agents (2026-12-24).** De volgende review leest
  de **laatste reply van een resolved bot-thread** als `dismissed`-finding
  (`pr_reviewer.py:_load_dismissed_key_issues` → `render_previous_findings`).
  Dat werkt alleen sinds m0nklabs/pr-agent#2 (de PR-Piet-fallback geeft de
  dismissed-lijst mee en matcht op path+body-fingerprint) én sinds
  `scripts/submit_review.py` de upstream-marker
  `<!-- pr-agent-key-issue-location: <12 hex> -->` op elke inline comment
  zet. Auto-resolved threads (de `resolve_threads`-job, github-actions) en
  PR-conversatie-comments tellen niet: alleen een resolve door iemand anders
  dan de bot. Daarom draagt elke review-body met bevindingen een `<sub>`-hint
  onderaan (`ANSWER_HINT` in `scripts/submit_review.py`): *reply in its
  thread and resolve the thread*. Bewezen op oelala #325 (24 dec 2026):
  antwoorden als issue-comment zijn nooit gezien; op pr-piet #31 herhaalde de
  review een finding waarvan de thread wel beantwoord en resolved was, tot de
  fallback-fix er was. Sinds 24 dec noemt dezelfde hint ook de dedupe: een
  `/review` op dezelfde head+model binnen 15 min na de vorige PR-Piet-review
  wordt stil overgeslagen (`submit_review.py --dedupe-window-minutes`, default
  15, 0 = dedupe uit; `find_reviews_for_head` + `model_in_body`) — wacht het
  venster uit of push een commit, anders gebeurt er na reply+resolve op een
  onveranderde head niets. De hint noemt het geconfigureerde aantal minuten
  (`answer_hint(args.dedupe_window_minutes)`) en laat de dedupe-zin weg bij 0.
- **Dedupe-skip spiegelt de bestaande review, niet het eigen verdict
  (2026-12-29, pr-agent#5).** Een run die door `submit_review.py` als
  duplicaat wordt overgeslagen (zelfde head+model binnen 15 min) post geen
  review, maar de workflow zette eerder wél de statuscomment op basis van het
  eigen (niet-geposte) review-JSON — een parallelle run kan daardoor een
  afwijkend verdict tonen (gezien: formele review APPROVED/0 findings, status
  "findings"). `submit_review.py --dedupe-skipped-file` schrijft de state van
  de bestaande review (`status_state_from_review_body`: clean/findings/
  skipped); de submit-stap geeft `dedupe_skipped`/`dedupe_state` door als
  step-output, de status-stap spiegelt die state en `tier1_clean`/
  `tier2_clean` wordt false zodat de dedupe-run geen tier 2 start. Beide
  dedupe-paden (4b-bis en de lock-hercheck 4g) schrijven het bestand.
- **Closed/merged PR → review overgeslagen.** Als de PR al gesloten of
  gemerged is op het moment dat de run start, is een review nutteloos
  (modeltijd weggooien). `review_tier1` heeft daarom een vroege `pr-state`
  guard die `gh api pulls/{n}` checkt en de hele job skipt zodra `state !=
  open`. Alle vervolgsteps (model, submit, detect) dragen
  `if: steps.pr-state.outputs.closed != 'true'`. Tier2 skipt automatisch mee
  (zijn `tier1_clean`-output ontbreekt dan). Dit dekt het race-venster
  "PR gesloten tussen trigger en run-start" — bv. PR #2 (gemerged 22:44,
  run gestart 22:53) dat anders onnodig 23+ min modeltijd verbruikte.
- **Gateway authentication uses Bearer**, not `X-Guardian-Org`:
  `Authorization: Bearer <key>`. Credential values stay out of docs and logs.
- **Resolve the credential source with the gateway owner before any key work.**
  Confirm the service's effective `GUARDIAN_LLMPROVIDER_GATEWAY_ROOT` / environment;
  [public path resolution](https://github.com/m0nklabs/guardian-llmprovider-gateway/blob/main/app/paths.py)
  derives `CONFIG_DIR` from that root (the checkout root by default).
  `guardian_apikeys_file()` selects the first existing file under `CONFIG_DIR`:
  `guardian.keys.yaml`, `guardian_apikeys.yaml`, then `api_keys.json`.
  The [public auth loader](https://github.com/m0nklabs/guardian-llmprovider-gateway/blob/main/app/proxy/auth.py#L581-L605)
  reads a token-to-record mapping; the existing review credential's record has
  `name: pr-piet`. Selection/provisioning stays with the authorized gateway owner.
  Inspect public source, **do not import or invoke the auth loader** to locate
  credentials: it can change permissions, migrate data and register secrets.
  Never create a legacy directory or dual-sync key stores. Resolving a file path
  alone does not verify the full live service configuration or key acceptance.
- **Runners:** org-pool `m0nklabs-runner-1..4`, labels `self-hosted`,
  `Linux`, `X64`, `gpu`. PR-Piet gebruikt géén GPU. GPU-jobs nooit zonder
  `bin/gpu-run.sh` (serieel-lock) — maar PR-Piet doet geen GPU-werk.
- **tree-sitter-versies** zijn gepind in `requirements.txt` (0.26.x).
  `Language()`-wrapper is verplicht in 0.26 (PyCapsule ≠ Language).
- Gateway-catalog (2026-08-26): `deepseek/deepseek-v4-flash-0731`
  (context 1M), `z-ai/glm-5.2` (max_tokens 16384), `~deepseek/...-latest`,
  `z-ai/glm-5.3`, `moonshotai/kimi-k3`. De modellen uit de oorspronkelijke
  spec (`deepseek-chat`, `qwen-2.5-coder-32b`, `deepseek-r1`) staan er NIET in.

- **Model per review kiezen: `/review=<model>` (2026-10-25).** Een
  `/review`- of `/review2`-comment mag het model voor die ENE run zetten:
  `/review=z-ai/glm-5.3`, `/review2=moonshotai/kimi-k3`. Zonder `=` geldt
  de geconfigureerde default (`model_tier1`/`model_tier2`). Twee mechanismen:
  1. **Allowlist als beleidspoort (harde regel 1).**
     `config/models.allowed.yaml` bevat de toegestane (open-weights)
     gateway-ids; `scripts/parse_review_command.py` weigert al het andere met
     exit 3 -> rode run + `::error::` (géén stille terugval op een ander
     model). Closed-weights (`openai/*`, `google/gemini-*`,
     `github-copilot/*`, `poolside/*`), presets (`@preset/*`),
     failover-ketens en embeddings staan er bewust niet in. Een model
     toevoegen = één regel in dat bestand. Bron van de ids:
     `guardian-llmprovider-gateway/data/modelfetch.txt` (route-prefixen
     `openrouter/`, `ai-kvm2-local/`, `nvidia/` worden genormaliseerd).
  2. **Fork-patch voor de `=`-vorm.** pr-agent splitst het eerste token niet op
     `=`, dus `/review=x` werd `Unknown command: review=z-ai/glm-5.3`. De fork
     (`m0nklabs/pr-agent`, commit `7117128f`) stript de waarde in
     `_run_command` zodat het kale `/review` overblijft; het model zelf komt
     NOOIT uit de comment-tekst maar uit de gevalideerde `config.model` env.
     **Waarom geen payload-rewrite:** actions/runner hermaterialiseert
     `event.json` vóór élke action-step
     (`ExecutionContext.WriteWebhookPayload`), en `GITHUB_EVENT_PATH` is een
     gereserveerde runner-variabele die een step-`env:` niet kan overschrijven.
     Beide routes zijn op 2026-10-25 gemeten en gefaald (zie journal).
  Zichtbaarheid: de check-naam blijft de geconfigureerde label-input (job-namen
  worden vóór de stappen geëvalueerd en kunnen geen step-output lezen), dus het
  échte model staat in de review-body (`head \`abc\` · model \`z-ai/glm-5.3\``),
  in de status-thread en in de run-summary. `--expect review|review2` houdt de
  tiers gescheiden: een `/review=x` beïnvloedt de second opinion niet.

- **Dubbele reviews/status-threads door parallelle runs (2026-10-25, caretaker
  PR #16).** Een `pull_request`-auto-review en een `/review`-comment starten
  ~1 s na elkaar. De caller zet `${{ github.event_name }}` in de
  concurrency-groep (bewust, sinds 2026-08-30, zodat een `/review` de
  auto-review niet cancelt) → twee groepen → **beide runs lopen parallel en
  posten allebei**. Symptoom bij de operator: "4 antwoorden op 1 /review"
  (2 formele reviews + 2 statuscomments). Twee fixes in de scripts, beide
  onafhankelijk van de caller:
  1. **Tijdvenster-dedupe in `submit_review.py`** (`--dedupe-window-minutes`,
     default 15): staat er al een bot-review op dezelfde head binnen het
     venster, dan slaat de tweede run het posten over. Buiten het venster
     blijft een bewuste her-review mogelijk; 0 = nooit dedupliceren.
  2. **Eén canonieke statuscomment in `upsert_status_comment.py`**: de
     canonieke thread is de **oudste** marker-comment (op `id`, monotoon) —
     niet de nieuwste-op-`updated_at`, want dan wezen twee runs elk naar de
     comment van de ándere run en bleef de eigen comment eeuwig op
     "review in progress" staan. Na de update worden extra marker-comments
     (onze eigen) verwijderd, dus één thread per PR.
  E2E: pr-piet-test PR #27 — auto-review + `/review` op dezelfde head gaf
  1 review en 1 statuscomment (log: "head b3f0c191 is 1.6 min geleden al
  gereviewed ... duplicaat overgeslagen"). Op caretaker #16 is de
  achtergebleven orphan-thread opgeruimd (dup verwijderd).
  **Caller-alternatief** (niet toegepast, raakt 49 repos): `cancel-in-progress:
  false` met één gedeelde groep serialiseert de runs in plaats van ze parallel
  te laten lopen.

## Dynamische commit-identity (auteur/committer = LLM-modelnaam)

Sinds 2026-08-27 is de git-identity op deze host niet meer automatisch `PR-Piet`.
Optie B (operator-besluit): commits moeten herleidbaar zijn naar het model dat ze
maakte — `deepseek-v4-flash-0731` (tier 1 / de implementerende pi-agent) of
`glm-5.2`. Implementatie in `bin/` (+ geïnstalleerd):

- **`bin/git-agent-identity.sh`** — bepaalt de modelnaam (prioriteit
  `AGENT_MODEL`/`PI_MODEL` env → `~/.pi/agent/settings.json` `defaultModel`
  → de `guardian/openrouter/<model>`-suffix) en exporteert `GIT_AUTHOR_*`/
  `GIT_COMMITTER_*` op `<model>@m0nklabs.dev`.
- **`gc`-shellfunctie** (in `~/.bashrc` via
  `bin/install-dynamic-commit-identity.sh`) — zet die env in HETZELFDE proces
  voordat `git commit` draait (bewezen: anders negeert git de identity).
  Override per commit: `AGENT_MODEL=glm-5.2 gc ...`.
- **Per-checkout lokale config** — voor checkouts waar de implementerende
  agent werkt (bv. `/home/flip/guardian-llmprovider-gateway`) is `user.name`/
  `user.email` op de modelnaam gezet, zodat ook niet-interactieve shells /
  andere git-tools de juiste identity gebruiken.

**Waarom géén hook/alias (bewezen, niet overdoen):** een `prepare-commit-msg`-hook
kan de auteur niet wijzigen (git legt die vóór de hook vast); git negeert een
`alias.commit` omdat `commit` een builtin is. Enige werkende routes zijn env-in-
hetzelfde-proces (`gc`) of per-checkout config.

**Terugdraaien:** `bin/install-dynamic-commit-identity.sh --unset <dir>` zet
lokale identity terug; de `gc`-blok in `~/.bashrc` verwijderen herstelt het
oude gedrag; de global identity van de host is `PR-Piet <pr-piet@m0nklabs.dev>`.

## Veilige workflows

- Mapper lokaal testen: zie README ("Lokale test").
- Workflow-wijzigingen: testen op een test-PR in een doel-repo voordat je
  `@main` laat verwijzen naar nieuwe logica (of gebruik een `@ref`-pinning
  in de caller).
- Gateway-key provisioning: the authorized gateway owner follows the
  credential-source resolution rule and public gateway source linked above.
  Reuse the existing review-only credential for installation; do not generate
  or duplicate keys as a documentation/setup shortcut.

## Status

- ✅ Phase 1 (Core Scaffold & AST Mapper): `scripts/repo_mapper.py` klaar en
  getest op fixture-repo (python/ts/go; truncate en ignore-patterns werken).
- ✅ Phase 2 (Workflow & Gateway): `reusable-pr-piet.yml` + `config/.pr_agent.toml`
  + `examples/caller-pr-piet.yml`; gateway-key `pr-piet` aangemaakt en
  geverifieerd (chat-call via gateway werkt).
- ✅ Phase 3 (Org-wide): repo publiek, org-secret `GUARDIAN_API_KEY`, e2e
  bewezen op test-PR's #10 (findings → tier 2 skip) en #11 (schoon →
  tier 2 draaide). Caller geïnstalleerd in **alle m0nklabs-repos én alle
  m0nk111-repos** (49/49, 2026-08-27), allemaal met
  `single_call_review: true` (1 modelcall). m0nklabs-repos draaien direct
  (org-runners online + org-secret visibility=all). m0nk111-repos hebben de
  caller klaarstaan maar draaien pas met eigen (repo-level) runners +
  repo-secret `GUARDIAN_API_KEY` — zonder runner blijft de job queued.
- ✅ Open punten afgerond (2026-08-30; bewijs + methodiek in
  `docs/HANDOFF.md` / `docs/AGENT_JOURNAL.md`):
  - **Auto-trigger in productie bewezen**: 13 productie-PR's (guardian
    #8-#15, caretaker #1-#7) draaiden pr-piet automatisch; zuivere
    opened-trigger hard bewezen op guardian #8 (bot-review 11m47s na
    opened, zonder /review-command); tier 2 (glm-5.2) 3x success in
    productie; map-job 12/12 waargenomen golven success, 0 failures.
    Bekend risico: één GitHub-side event-delivery-misser (guardian #14,
    hersteld via re-trigger).
  - **Latency-benchmark deepseek vs glm** (identieke review-payload via de
    gateway): glm-5.2 16,5s → complete review (1229 tok, stop);
    deepseek-v4-flash-0731 74s+ zonder content (4000 tok puur reasoning,
    finish_reason=length) — deepseek verbrandt hele token-budgets aan
    reasoning, exact het bekende "Empty content (length)"-faalmode.
    Let op: de gateway heeft een response-cache voor identieke payloads
    (0,3s herhaal-respons met zero-usage; geen productie-impact).
  - **GitHub App-variant voor fork-PRs: uitgesteld** tot de eerste echte
    externe fork-PR (criterium: `head.repo.full_name != github.repository`
    of menselijke auteur met association NONE/FIRST_TIME_CONTRIBUTOR).
    0 fork-PR's in 435 gescalede PR's. Ontwerp + operator-checklist:
    README-sectie "Fork-PRs en secrets".
- **Mapper-truncatie-bug gefixt (a1633f8, 2026-08-30)**: de hard-truncate
  van het token-budget kon een héle sectie weggooien wanneer de inkorting
  1-12 tokens overschreed (gevonden op PR #12 guardian: de
  symbolen-sectie van 31k tokens verdween, context kromp naar 200 tokens).
  Fix: 12-token marker-reserve in de keep-loop — een ingekorte sectie past
  gegarandeerd. Daarnaast: symbolen-sectie op **churn-volgorde** (de
  kern van de PR overleeft truncatie, niet de alfabetisch-eerste
  bestanden). Live voor alle callers (`pr_piet_ref` default = main).
  Mapper getest op productie-PR's: guardian PR #12 (+2803/-283; full AST
  path 2,0s) en caretaker PR #1 (complete 4-sectie map, 2710 tok, 0,33s).
- **`max_diff_bytes` verhoogd naar 512 KB + caller-input (2026-08-30)**: de
  100 KB-spec-waarde liet zware productie-PRs vallen in de diff-only
  fail-safe (guardian PR #12, 214 KB, kreeg in CI alleen een bestandslijst).
  Nieuw: reusable-input `max_diff_bytes` (default 524288) → map-job geeft
  die door als `--max-diff-bytes`; callers kunnen per repo afwijken.
  E2E bewezen op pr-piet-test PR #8: 186 KB diff → `max 524288` in de
  map-log, 703 symbolen, 4051/4096 tokens (2 onafhankelijke runs).
