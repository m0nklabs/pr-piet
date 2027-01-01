# AGENT_JOURNAL — append-only findings log

> Facts that had to be dug up, live-test results, lessons. Append-only; cold file
> (not loaded into the prompt). Promote stable rules to AGENTS.md only in batched
> passes.

## 2026-08-30 — mapper production test + open points

- **Gateway keys file** `/home/flip/llama_cpp_guardian/config/guardian.keys.yaml`:
  top-level key IS the bearer token (e.g. `oelala_<hash>`); client identity lives in
  `metadata.client` OR only in `name` — the pr-piet key has `name: pr-piet` and no
  `client` field. Match on `name` when extracting programmatically; never echo the key.
- **Gateway ports**: 11434 (0.0.0.0) and 11436 (127.0.0.1 host-loopback). From the
  host, use `http://127.0.0.1:11436/v1`; from containers, `http://172.17.0.1:11434/v1`.
- **Catalog** (2026-08-30, `/v1/models`): both tier models present as
  `openrouter/deepseek/deepseek-v4-flash-0731` and `openrouter/z-ai/glm-5.2`.
  Direct gateway calls accept the bare route names (`deepseek/deepseek-v4-flash-0731`,
  `z-ai/glm-5.2`); the `openai/`-prefixed variants are rejected as "invalid model ID"
  by the gateway itself (the prefix is a litellm client-side routing directive and is
  stripped before the request leaves litellm).
- **deepseek-v4-flash-0731 is a heavy reasoning model**: with `max_tokens=500` the
  entire budget went to the reasoning field (`reasoning_tokens=3999` at 4000) and
  `content=null`, `finish_reason=length`. Any caller asking for short reviews from it
  must budget for reasoning tokens. This reproduces the known pr-agent "Empty content
  (finish_reason: length)" failure mode outside CI.
- **glm-5.2 also reasons but stops in time**: 1229 completion tokens (922 reasoning),
  `finish_reason=stop`, real review finding produced.
- **Gateway response cache exists**: an identical chat payload repeated 40 s later
  returned in 0.3 s with a FRESH response id, zero usage, identical content — i.e.
  litellm/gateway-level response cache, not a client cache. Benchmark repeats must
  vary the payload. Production impact ≈ nil (payloads differ per PR/diff).
- **Mapper truncation bug (fixed in a1633f8)**: exact numbers from spy instrumentation
  on PR #12 data — keep-loop reached `used(200) + 3891`; marker pushed part to 3902;
  outer check `200 + 3902 > 4096` → `break` dropped the 31 415-token symbols section.
  Root cause: the keep-loop condition ignored the marker bytes and used a different
  join expression than the final part, so a truncated section could miss budget by
  1–12 tokens. Fix: +12-token marker reserve inside the keep-loop.
- **Diagnosis method that worked**: (1) reproduce in isolation by importing the module
  and calling `build_context` directly; (2) monkeypatch `approx_tokens` with a stack-
  reporting spy to see the exact failing comparison; (3) `git stash` apples-to-apples
  old-vs-new on the same fixture to attribute the regression. Static reading alone
  failed three times before the spy pinpointed it.
- **`approx_tokens(list)` log bug**: `approx_tokens` uses `len(text)//4`; passing the
  `summary` LIST gave `len(list)//4` = 4 (items, not chars). Type-checking hint: the
  function signature says `text: str` but nothing enforces it.
- **Production evidence cross-check habit**: subagent reported first bot review on
  guardian #8 at 20:02:22; direct API read showed `submitted_at 20:02:26` (report
  likely used the comment timestamp vs review object). Immaterial to the conclusion
  (~11m47s after opened), but when copying timestamps into docs, re-read the primary
  object.
- **pr_piet_ref defaults to `main`** in the reusable workflow inputs → mapper/config
  fixes pushed to main are live for all 49 callers on their next run, no caller update
  needed.

## 2026-08-30 — diff-cap verhoging (512 KB)

- **701 vs 703 symbolen**: lokaal telde ik 700 functies + 1 klasse = 701; de
  mapper meldt 703 (docstring-niveau verschil in tellingsgrens, geen functie).
  Wanneer je mapper-tellingen vergelijkt met bronanalyse, verwacht ±2.
- **Draft → ready_for_review dubbel-trigger**: PR #8 vuurde twee runs af
  (opened + ready_for_review 29 s later); de concurrency-group annuleerde de
  eerste ná een al succesvolle map-job. Klassiek patroon: laat draft-PR's weg
  als je alleen één run wilt, of accepteer de cancel.
- **De review-bot vlagde de branch-pin zelf** ("Temporary Pin", CHANGES_REQUESTED):
  het verdict-beleid werkt zoals ontworpen — mutable pins zijn een terechte
  bevinding. Voor toekomstige caller-pins: verwacht die bevinding en sluit de
  PR na verificatie.
- **Mapper-aanroep in de map-job gebruikt `${MAX_DIFF_BYTES}` als string** in de
  shell — workflow input type `number` stringified netjes; geen quotes-probleem.

## 2026-08-30 — token-verbruik-analyse (gateway capture)

- **Gateway-capture lokatie**: `/home/flip/llama_cpp_guardian/data/capture/guardian_capture_*.jsonl.gz`
  (rotatie per ~1-1,5 h; naam = start-epoch; `current` = actief). Vlak record-schema:
  `prompt_tokens`, `completion_tokens`, `total_tokens`, `reasoning_content`,
  `response_content`, `duration_ms`, `client_ref` (hash van de key), `timestamp_utc`.
  Let op: `completion_tokens` kan als float serialiseren (`131072.0`) — match met
  int(), niet met substring. `guardian_capture_current.jsonl.gz` is vaak truncatief
  (EOFError bij lezen) — per bestand try/except.
- **client_ref-hash van pr-piet**: `07bc50a6220f5714951bbf88f3ef304b7671eaf621f19b00213386af1117bd5b`.
  Capture bevat géén request-payload → PR-identificatie via timing kruisverwijzen.
- **Dashboard-tijden = request-START**: de capture-`timestamp_utc` is het EIND
  (duur erbij optellen). Voorbeeld: gebruikers-zag 18:56 → call eindigde 17:09:13Z
  met duration 735,8 s.
- **Output = reasoning + content**: deepseek-v4-flash-0731 zet vrijwel alles in
  `reasoning_content`. Geval 30-08 17:09Z: 23.331 output = ~23.290 reasoning
  (92.696 chars) + 148 chars echte review-YAML (`key_issues_to_review: []`).
  glm-5.2: 16 calls, 27,5k output totaal, 500 tokens leeg — orde groter efficiënter.
- **Runaway-calls**: 7x op 30-08 output = 131.072 (harde output-cap DeepInfra, 2^17)
  met reasoning_len=0 ÉN content_len=0 → 922.004 output-tokens = **39% van het
  pr-piet-verbruik die dag was weggegooide output**. Duur tot 2383 s — dáár moet
  nog uitgelegd worden waarom ai_timeout=900 en de provider-cap (1200 s) niet
  klapten (vermoeden: duration_ms omvat failover-retries; `attempts`-veld bestaat).
- **Succesvolle calls hadden max ~44,6k output** (09:24Z, content slechts 3.566
  chars) → een max_tokens-cap moet ≥ ~48-65k om geen succesvolle reviews te breken.
- **Input-bereik 30-08**: 17k-67k. Zware full reviews ~60-67k in; 17k past bij
  incrementele push-reviews of kleinere PRs (pr-agent prunt de diff op model-budget).

## 2026-08-30 (avond) — modelvergelijkingssporen + capture-bugs

- **131k-runaways opgelost (dubbele oorzaak):** (1) pr-agent stuurt geen
  max_tokens → DeepInfra service-default 131.072 gold (fork-knop
  `config.max_output_tokens` bestaat, default 0 = niet verzonden;
  litellm_ai_handler.py:720-725, 864-867); (2) deepseek's reasoning-behoefte
  is sterk run-variabel (5,3k tot ≥16k op identieke payload) — bij 4k budget
  praktisch altijd length/null, bij 16k nog 1/2 runs length.
- **glm-5.3-flash is géén runaway-case** (eerdere 4k-test was een
  budget-artefact): stopt natuurlijk bij ~9k totaal (8,5k reasoning,
  2,6k chars content, stop). Mijn eerste framing "zelfde probleem als
  deepseek" was te sterk — gecorrigeerd.
- **reasoning-cap `{"reasoning":{"max_tokens":N}}`:** gateway filtert hem
  niet weg (routing.py prepare_cloud_candidate_request 1-op-1 doorgifte);
  effectief bij glm-5.3-flash via Z.AI (reasoning 8460 → 111/267, 7×
  sneller, méér content), WERKLOOS bij deepseek via DeepInfra (genegeerd:
  15.999 reasoning, length, null). N.b.: de fork verstuurt reasoning-params
  alleen bij `openrouter/`-modelnamen — `openai/...` gaat zonder; cap-injectie
  moet dus gateway-side (of fork-patch).
- **E2E tier-1 kandidaten met 3 geplande bugs (pr-piet-test #9/#10):**
  glm-5.3-flash 3/3 + formele review (CHANGES_REQUESTED, 73 s);
  glm-5.2 3/3 inhoudelijk maar 0/2 formele reviews — suggested_fix brak de
  YAML-parse (block-scalar-indentatie) in submit_review.py. dm-rate:
  glm-5.2 reasoning 47-63% van out vs glm-5.3-flash 81% (en deepseek 88-96%
  in productie).
- **Nieuwe stack-bug ontdekt (submit_review.py):** parse-faal bij een
  éérste review (geen vorige review op de PR) exit 0 → groene run met
  háár geen review geplaatst; de rc-3 `::error::` fail-safe triggert alleen
  bij stale-repost. Schendt harde regel 2. Fix-kandidaat samen met de
  YAML-robustheid.
- **Capture-bug G1 bevestigd met repro + root cause:** non-stream extractor
  (capture_dispatch.py:264-357) leest nooit message.reasoning(_content) en
  pakt finish_reason van het verkeerde niveau (message i.p.v. choice);
  ds-cap-probe: raw 67.971 chars reasoning → capture 0/0 (usage wél juist).
  Calls mét content tonen tot 141k chars reasoning — geen size-limiet, wel
  een pad/veld-bug. finish_reason ontbreekt óók in het record-schema (C4).
- **Capture-scan-pitfalls (nog steeds geldig):** floats in completion_tokens
  (16.000,0), EOFError op _current, glob-epoch-prefix filtering; nonce in
  user-veld nodig — de response-cache zit in OpenRouter zelf
  (X-OpenRouter-Cache; key = SHA-256 body+user, providers.py:627-631).
- **G2 (39,7-min call) versmald:** cancellation-machinerie bestaat voor beide
  paden (queue_helpers.py:88 watcher + _await_or_cancel_request
  routing.py:940-946) en de service (PID 1239, gestart 29-08) had die code al;
  geen disconnect-logregel → ofwel is_disconnected() vuret niet voor
  non-streamed requests in de docker→nginx-keten, ofwel brak de client nooit
  af. Repro-plan in het bugreport-JSON.

- **Naleving (E2E-detail):** beide kandidaat-modellen negeerden de
  [verified-bug]/[hypothetical]-classificatie-instructie uit
  extra_instructions (bevindingen kwamen ongetagd binnen; de conservatieve
  verdict-default greep in). Prompt-naleving is dus geen modelgarantie — het
  graderings-beleid (verdict_from_review) is de echte rem.
- **Provider-routing is variabel:** glm-5.2 kwam in de E2E via Novita, in
  productie via Baidu; glm-5.3-flash consistent via Z.AI. Vergelijkingen
  tussen modellen zijn dus óók provider-serving-vergelijkingen (denk- aan
  per-provider caps en reasoning-param-ondersteuning).

- **Exacte token-splitsing (addendum, vervangt char-schatting):** de fork-logs
  bevatten `completion_tokens_details.reasoning_tokens` — de splitsing is nu
  exact, geen schatting. glm-5.3-flash review-call: 3852 out = 3129 reasoning
  (81,2%) + 723 content; glm-5.2: 1241/1681 out = 581/1059 reasoning (47-63%)
  + 660/622 content. Content-volume gelijk (~620-723 tok); glm-5.3-flash
  betaalt 2,8-5× meer reasoning ervoor — en levert als enige valide
  review-YAML (glm-5.2 0/2 formele reviews). Nugebruik voor de capture:
  het veld zit in de response-usage en kan gespiegeld worden (C5).

- **`config.custom_model_max_tokens` is load-bearing (subagent C-detail):**
  `get_max_tokens()` (algo/utils.py:1147-1170) kent de exacte modelnaam
  `openai/deepseek/deepseek-v4-flash-0731` (en evenmin
  `openai/z-ai/glm-5.3-flash`) niet in MAX_TOKENS → zonder de env
  `custom_model_max_tokens` CRASHT de review op utils.py:1165
  (Exception). De env-waarde zelf doet alleen input-clipping
  (min met max_model_tokens=64000); nooit verwijderen bij een modelwissel.
- **"Empty content"-faalmode eindigt ROOD (code-bevestiging):**
  litellm_ai_handler.py:970-979 raise APIError bij lege content met
  onderscheidende warning (finish_reason erin) → @retry
  MODEL_RETRIES=2 = precies 1 retry (regel 561-565) → reraise →
  submit_review.py exit 3 → rode workflow. De fail-safe is dus ook voor de
  nieuwe tier-1-code gesloten; let op de asymmetrie: in het STREAMING-pad
  zou hetzelfde geval alleen op DEBUG loggen (litellm_helpers.py:76-78) —
  niet onze route.
- **Onze route is non-streaming (bevestigt G1-pad):**
  STREAMING_REQUIRED_MODELS=["openai/qwq-plus"] + force_streaming default ""
  → non-streaming acompletion voor openai/-modellen; de body-loze
  capture-records kwamen dus inderdaad door de non-stream extractor
  (capture_dispatch.py) — consistent met de G1-root-cause.

- **Incident 2026-08-30 20:18-20:27 (caretaker PR #8): rode runs op gewone
  comments.** Oorzaak: élke issue-comment triggert PR-Piet; m0nk111 postte
  status-comments ("Slot — review-cyclus afgesloten", met `**Head:**`
  -markdown) en pr-agent parseerde daar "**head:" als commando
  ("Unknown command") → geen modelcall → submit exit 3 → rood. NIET het
  nieuwe model: de 20:56-`/review`-run op dezelfde PR slaagde normaliter.
  Fix: commando-guard in map + review_tier1 — alleen comments met een
  commando op een eigen regel (`/review`, `/improve`, ...) doorlopen;
  andere comments skippend (geen rode run; harde regel 2 blijft intact,
  de guard draait vóór er een modelcall is). Getest tegen de exacte
  comment-bodies van vandaag (10/10 lokalen) + live sandbox-verificatie.
  Voorwaarde aan gebruikers: commando op een eigen regel; commando mid-regel
  wordt bewust genegeerd.

- **Live E2E-bewijs guard (subagent, pr-piet-test PR #11, 2026-08-30
  22:40-22:50Z):** ① pull_request-run 33339768220 success — volledige
  pipeline (map + tier1 glm-5.3-flash + tier2), guard proceed=true;
  ② comment zonder commando → run 33339959995 success met álle functionele
  steps skipped + guard-notice in beide jobs; ③ "/review" → run
  33340085748 success, volledige review geplaatst. PR gesloten (niet
  gemerged), branch verwijderd, caller gerevert naar @main. Methodische
  nuance: issue_comment-workflows draaien ALTIJD vanaf de default branch —
  caller-pins voor comment-tests moeten daarom tijdelijk op main van de
  doel-repo (gevestigd pin/revert-patroon).

- **Runaway #2, nu op het nieuwe model (23:16:02Z):** glm-5.3-flash op een
  65k-input PR verbrandde het VOLLEDIGE 131.072-token plafond (1725 s,
  content=0) — het deepseek-signature. Conclusie-verscherping: de runaway-
  drempel is taakgrootte-gebonden (input ≥ ~50-65k tokens), niet model-
  gebonden; "stopt natuurlijk" gold slechts tot ~40k input. Tevens G2
  live bevestigd: 1725 s > ai_timeout=900 — de client-brake faalde
  (timeout/abort-cancelde de upstream niet; orphan-patroon), en de run werd
  om 23:32 gecanceld → 28,7 min modeltijd weggegooid.
- **Mitigatie tier-1:** `config.max_output_tokens: "49152"` in het tier-1
  env (fork-knop litellm_ai_handler.py:720-725, kwargs.setdefault) — per-job
  gescope dus veilig voor glm-5.2's 16384-cap in tier-2. Begrenst de
  server-side schade (incl. orphans) op ~48k tokens / ~650 s; laat het
  échte fix (reasoning-cap injectie, gateway-side) de calls laten slagen.
  De E2E-kwaliteitsvraag bij cappen (operator-doubt) blijft staan: voor de
  runaway zelf is cappen strikt beter (null content kan niet slechter), voor
  zware wél-geslaagde calls blijft de A/B-aanbeveling overeind.

- **Live E2E-bewijs output-cap (subagent, pr-piet-test PR #12, run
  33343193064):** env-dump tier-1 toont `max_output_tokens: 49152`, tier-2
  dump toont `0` (per-job scoping bewezen); directe gateway-probe
  max_tokens=49152 → HTTP 200, stop, verse usage ($0,00053, 33,6 s) —
  Z.AI accepteert de waarde. PR gesloten (nooit gemerged), branches
  verwijderd, sandbox-main ongewijzigd.

- **Coverage-bug (guardian PR #17, 00:2xZ):** review zei "No major issues
  detected" terwijl 10/33 bestanden waren overgeslagen vanwege het
  token-budget (incl. capture_dispatch.py — het G1-bestand — en
  stream_assembler.py); tier-2 deelt dezelfde 64k-clip → dubbel valse
  geruststelling. Oorzaak: max_model_tokens=64000 (deepseek-era) vs
  ~85-95k diff-tokens. Ontbrekende schakel uit de catalogus:
  glm-5.3-flash heeft 1M context én provider-default reasoning effort
  = max/mandatory — de provider kiest max zolang niemand een
  reasoning-parameter stuurt.
- **Fix (fork 3934878 + workflow):** fork-knop `config.reasoning_max_tokens`
  voor openai/-modellen (spiegeling van de openrouter-block; inert bij 0);
  tier-1 env: reasoning_max_tokens=32000 (denken gebonden ~7 min, content
  stroomt daarna vrij), max_model_tokens=128000 (volle diff past in 1M
  context), max_output_tokens=49152 blijft backstop. Tier-2 ongewijzigd.

- **Acceptatietest coverage-fix (guardian PR #17, run 33386534150):**
  joblog `Tokens: 116467, total tokens under limit: 128000, returning full
  diff` (voor: `over limit: 64000, pruning diff`) → 0 ontbrekende
  bestanden (was 17). Kernbestanden hebben nu bevindingen + inline
  threads: echte OverflowError-fail-open bevinding in capture_dispatch.py
  (de review vond dus wát de gedeeltelijke review gemist had!). Modelcall
  52,9 s (was 754 s bij zelfde PR, oude config) — reasoning-budget = 14×
  sneller. Capture: prompt 120389 / completion 2152 / 50523 ms.
  Verdict CHANGES_REQUESTED (conservatieve gradering correct).
  De kwaliteits-doubt van de operator is hiermee empirisch beantwoord:
  gebonden reasoning + volledige coverage = BETERE reviews, niet slechtere.
- **Push/run-race-les:** een /review-comments-run resolveert main op
  run-start; een push tijdens een lopende run wordt niet meegenomen —
  bij acceptatietests na een push: check de config-dump in de joblog
  (of de "Applying reasoning budget"-regel) vóór je concludeert.

- **Productie-bevestiging (cryptotrader PR #380, run 34114070005, 09-02
  11:14:57Z):** de volledige herstelde stack live bewezen — reasoning-budget
  32000 actief (logregel), formele review CHANGES_REQUESTED met 3 inline
  threads + suggested_fix, coverage schoon (6 bestanden volledig), tier-1
  job 61 s, nul faal-signaturen (finish stop, 0× length/empty). Ving
  terecht een ticket-mismatch (PR Kelly-docs vs ticket pytest-bump) +
  duplicate-route-bug. En op cryptotrader PR #453: tier-2 (glm-5.2)
  draaide als second opinion na tier1_clean — de gate werkt. G3-fix door
  de guardian-agent bevestigd via bare-name probe (HTTP 200, was 404).
  Les: pull_request- en issue_comment-runs horen bij VERSCHILLENDE PR's —
  attribueer runs via de API (head-branch/PR-nummer), niet op vermoeden.

- **"Review start niet" op guardian PR #22 (09-22 23:10-23:15):** twee
  /review-runs renden 2-3 min en werden gecanceld; 4 ecc-tools[bot]
  audit-comments triggerden runs die tijdens de concurrency-claim de
  lopende reviews vermoordden (cmdguard skipte ze pas erna — te laat).
  Oorzaak: oude caller-sjabloon zonder event-split én zonder
  bot-comment-bescherming. Fix dubbel: (1) guardian-caller direct
  gepusht (b38a6ca): concurrency-groep event-gesplitst + unieke groep
  `-nc-<comment-id>` voor niet-commando-comments (startsWith '/'-check in
  de expressie); (2) caller-sjabloon examples/caller-pr-piet.yml bijgewerkt
  (sjabloon v3). Overige 48 callers draaien nog de oudere varianten —
  rollout is handmatig per repo. /review op PR #22 hergetriggerd.

- **Caller-fix v3 live bewezen (guardian PR #22, run 35824369516, 09-23
  05:54-05:59Z):** review-run draaide ononderbroken uit (4m35s, success)
  op de gefixte caller (headSha = caller-fix-commit) — geen cancels ondanks
  eerdere bot-storm; formele review (COMMENTED, 0 issues, coverage vol),
  reasoning-budget-regel aanwezig, tier-2 (glm-5.2) draaide als second
  opinion in persistent-comment-mode. ecc-tools[bot]-installatie: operator
  moet zelf uninstallen via org-UI (token mist admin-scope); de 4
  audit-comments op PR #22 zijn verwijderd. Resterend: caller-rollout
  naar de overige ~48 repos (sjabloon v3 staat in
  examples/caller-pr-piet.yml).

- **Tier-2 gate #2 live (4e6eae0, 09-23):** tweede poortwachter
  `scripts/tier2_pending_guard.py` — tier-2 skipt zolang de laatste
  pr-piet CHANGES_REQUESTED (marker `pr-piet-review:v1`) gepind is op de
  huidige head; een fix-push heropent de gate. Motief: de
  guardian-PR-#22-observatie (tier-2 bevestigt "no major issues" terwijl
  er open suggesties staan). Workflow: nieuwe `pending-cr`-step in
  review_tier1 VÓÓR de submit (pre-run staat), output `pending_cr`, gate
  = `enable_tier2 && tier1_clean && pending_cr != 'true'`. E2E
  (pr-piet-test PR #14, gesloten niet gemerged): zuiver bewijs —
  pending_cr=true ÉN tier1_clean=true → tier-2 skip uitsluitend door de
  gate; na fix-push pending_cr=false + tier-2 ran (51 s). 9/9 unit-tests
  (tests/test_tier2_pending_guard.py). Lessen: (1) issue_comment-runs
  nemen de caller van de default branch — caller-pins moeten dus óók op
  main staan om een branch-ref te testen; (2) een fixture die in de
  docstring zegt "intentionele bug" wordt door glm-5.3-flash NIET
  gevlagd (leest de intentie, weigert te flaggen) — test-faults moeten
  eruitzien als echte bugs.

- **Upstream pr-agent sync geployd (fork main 3934878f→633a2361, 09-23):**
  441 upstream-commits gemerged, nul git-conflicten, álle 7 fork-patches
  bewezen behouden. Kritische les: git kon het NIET zien — upstream
  fold-commit e8077630 verwijderde `Dockerfile.github_action` (GHA-image
  nu target `github_action` in docker/Dockerfile, uv-based); de fork
  wijzigde action.yaml maar niet het Dockerfile → geruisloze verwijdering,
  pas de E2E ving het (`no such file or directory`). Fix 633a2361:
  Dockerfile.github_action hersteld als 1:1-kopie van upstream's
  base+github_action stages — keep-in-sync-eis gedocumenteerd in
  PR-PIET-PATCH.md. Upstream-native reasoning-antwoord: hun
  `reasoning_max_tokens` is openrouter/-route-only → ons
  config.reasoning_max_tokens-blok blijft nodig (nu op regel 2684 van de
  handler). Upstream-testsuite 268/268 groen op de merged tree. E2E:
  from-source build, reasoning-budget-regel verbatim, CHANGES_REQUESTED +
  correcte suggestion-fence (ving een echte chunking-bug), tier-2-gates
  conform. Post-deploy-verificatie draait op guardian PR #26.
  Sync-procedure-eis: fork-main-push alléén na E2E via caller-pin.

- **Post-deploy-bewijs (guardian PR #26, run 35861526166, 09-23 12:38):**
  DEPLOY-GEVALIDEERD — eerste productie-review op de gesyncte fork:
  from-source build van main (Dockerfile.github_action), budget-regel
  verbatim, pending_cr=true (CR op actuele head 6a6c1d74) → tier-2
  skipt, formele review CHANGES_REQUESTED geplaatst. Nuance: 1 inline
  thread overgeslagen (locatie niet op toegevoegde diff-regel — bekende
  GitHub-API-limitatie, skip-filter werkte, geen 422). Sync-cyclus
  volledig afgerond.

- **Caller-sjabloon v3 org-breed uitgerold (09-23):** 47/47 callers
  bijgewerkt (74 repos gescand, 49 callers, guardian uitgesloten want al
  v3, pr-piet sjabloon-repo buiten scope), 0 gefaald, spot-checks ok.
  Inclusief caretaker (de v1-oorzaak van de cancel-mysterie van 09-01).
  Les ×2: code search was stilletjes incompleet (19/49 gevonden, mét
  incomplete_results:false) — fallback `gh repo list` per scope was
  nodig; dry-run ving 3 bouwbugs vóór de eerste PUT. Correctie op het
  subagent-rapport: `examples/caller-pr-piet.yml` stond AL op v3
  (ec1e7ed) — de beweerde v1-achterstand klopte niet (geverifieerd via
  grep + git log).

- **Één review = één post (27e5526 op main, 09-24, operator-beleid
  guardian PR #27):** clean review post NIETS (contentless-skip in
  submit_review.py, exit 0; tegenstrijdige output — body clean maar JSON
  mét issues — post wél, JSON wint); workflow-step "Ruim review-sporen op"
  verwijdert na geslaagde submit de guide-comment +
  persistent-pointer-comments van die run (gate op submit-success: exit 3
  fail-safe laat alles staan). Eindbeeld: clean = 0 posts, findings = 1
  formele review + inline. E2E (pr-piet-test PR #16, gesloten): fase A
  clean 0 posts + sweep-log; fase B findings precies 1 review + 1
  suggestion-fence. Trade-off bewezen: incremental anker zit in de
  guide-comment (upstream get_previous_review scant alleen
  issue-comments) → volgende push = full review; de review-body bevat
  nu `persistent_finding_state` JSON + marker — of formele reviews als
  anker kunnen dienen (fork-patch: get_previous_review ook over
  reviews) is een open vervolg-optie. Tier-2 org-breed uit (48/48
  callers, enable_tier2: false). Les: workflow-bestand pinnen is niet
  genoeg — scripts komen uit pr_piet_ref (default main), dus E2E-pins
  moeten ALLEBEI zetten.

- **Tier-1 → deepseek-v4.1-flash + /review2 (2026-10-03, operator-besluit;
  main 5668d44, fork-main 63850809):** tier-1 draait nu
  `openai/deepseek/deepseek-v4.1-flash` (E2E: reasoning 1525/157 tok, 2×
  finish stop, ~18 s modeltijd, 90 s run — de 131k-runaway uit augustus
  wordt door reasoning_max_tokens=32000 + max_output_tokens=49152 volledig
  getemd). Tier-2 draait NIET automatisch meer (workflow-default
  enable_tier2=false + 48/48 callers), maar op verzoek via `/review2`:
  cmdguard herkent het commando, tier-1's reviewstappen skippen, tier-2
  (model_tier2 = glm-5.3-flash) draait en post een EIGEN formele review +
  werkt dezelfde persistente status-thread bij.
  **Belangrijke les (bewezen uit runner-bron):** een host-side herschrijving
  van `GITHUB_EVENT_PATH` werkt NIET — actions/runner v2.337.0
  hermaterialiseert event.json vóór élke action-step
  (`ExecutionContext.WriteWebhookPayload`, `ActionRunner.cs:141`); de fix is
  een fork-alias `command2class["review2"] = PRReviewer` (patch #5 in
  PR-PIET-PATCH.md). Verder: gefaalde runs zetten de status-thread nu op
  "review failed" (hing eerst op "in progress"), het verdict staat ook in de
  run-summary, en tier-2 kreeg `require_suggested_fix` + single-call
  suggestiebron zodat de second opinion ook Apply-knoppen heeft.

- **Check-naam cosmetisch (main, 2026-10-03):** de tier-jobs tonen de
  routingprefix (`openai/deepseek/deepseek-v4.1-flash`) in de PR-checks, wat
  als OpenAI-hosting leest. Toegevoegd: display-only inputs
  `model_tier1_label`/`model_tier2_label` (default `deepseek-v4.1-flash` /
  `glm-5.3-flash`) die alleen in de jobnaam gebruikt worden; het echte model
  + de verplichte `openai/`-prefix blijven ongewijzigd (harde regel 5).
  Bewust NIET gekozen: de prefix vervangen door `litellm.custom_llm_provider`
  — dat geeft twee manieren om hetzelfde te doen op precies het punt waar een
  routingfout stil buiten de gateway kan routeren.

- **Check-namen live geverifieerd (2026-10-03, run 37152648074 op
  pr-piet-test PR #21):** tier-1 checkt als `Review tier 1
  (deepseek-v4.1-flash)` (geen routingprefix), tier-2 als statische
  `Review tier 2 (second opinion)` — geskipte jobs in reusable workflows
  renderen hun `name:`-expressie niet (bewezen: de oude naam verscheen
  letterlijk als `${{ inputs.model_tier2 }}`), vandaar de statische naam
  voor de standaard-geskipte tier-2. Dezelfde run bewees end-to-end op
  main: sobere review, inline suggestie met de juiste fix, één
  status-thread, nul pr-agent-resten.

- **Incrementeel anker hersteld (2026-10-04, ANKER-WERKT E2E op pr-piet-test
  PR #23):** pr-piet ruimt de pr-agent guide-comments op (één-post-beleid),
  dus het incrementeel anker (`/review -i`) moest uit de FORMELE review
  komen. Twee helften: fork `m0nklabs/pr-agent` main `67d458d5` scant nu ook
  formele reviews in `get_previous_review` (patch #6, `_ReviewAnchor` want
  reviews hebben `submitted_at`); pr-piet schrijft de identity-marker
  (`<!-- pr-agent:review:full|incremental -->`) DIRECT ná de heading in de
  sobere review-body — de matcher scant alleen de eerste 5 regels
  (`_REVIEW_IDENTITY_HEADER_LINES`), achteraan geplakt (regel 11) werd het
  anker gemist (eerste E2E: elke push een full review). Regressietest
  verankert de positie. Push-run logt nu `## Incremental PR Reviewer Guide`
  + commits_range sinds de gereviewde head; nul "No previous review found".
  pr-piet main `209c63e` (pinnen terug naar fork@main), fork main
  `67d458d5`.
- **Output-budget faal op mega-PR's gefixt (2026-10-04, guardian PR #28,
  PR28-OK op run 37215743515): 3× "Failed to review PR" met exact 49.152
  completion tokens, finish_reason=length, prompt ~83k (gateway-capture).**
  Twee ontdekte knoppen: (1) de output-cap 49152 was de begrenzer (input en
  timeout niet) → 98304; LET OP: max_output_tokens moet ONDER
  config.max_model_tokens (128000) blijven — de fork pre-flight
  (`token_budget.require_input_capacity`) reject deterministisch bij
  ≥window (131072 gaf −2072, geen modelcall, exit 3). (2)
  `config.reasoning_max_tokens` in de env was DODE config: de fork leest de
  reasoning-budget uitsluitend uit `[openrouter]` (litellm_ai_handler:1892);
  nu in `config/.pr_agent.toml` `[openrouter] reasoning_max_tokens = 32000`
  → logregel "Applying reasoning budget … reasoning.max_tokens=32000"
  actief. Daarnaast: pr-agent vangt model-fouten zelf af (post "Failed to
  review PR", exit 0) en de oude fail-safe eiste een stale guide-comment
  die de sweep opruimt → stille groene run. Nieuw: `find_review_failure`
  (alleen bot-comments ná `since`) → return 3 → rode run; live bewezen (run
  37215082622: exit 3 bij de pre-flight-reject). Eindresultaat: finish=stop,
  37.221/98.304 tokens, formele review CHANGES_REQUESTED met marker op
  regel 2. pr-piet main `817814d`/`128c385`/`0fe6aee`.

- **Tier-2 budgetten gecorrigeerd (2026-10-04, operator-vraag "glm-5.3 op
  131k?"):** `custom_model_max_tokens: 131072` voor tier-2 was een
  configuratiefout — OpenRouter-metadata: `z-ai/glm-5.3-flash` heeft
  context 1.048.576 en route-output-cap 943.717; 131.072 was de
  ROUTE-OUTPUT-cap van augustus (runaway-scenario) die toen als
  context-window genoteerd raakte. Nu: `custom_model_max_tokens: 1048576`,
  `max_model_tokens: 512000` (gelijk aan tier-1, volle diff-dekking) en een
  NIEUWE `max_output_tokens: 98304` (tier-2 had géén cap → glm kon bij een
  runaway tot ~944k branden). pr-piet main `4001fb8`. /review2-verificatie
  op een mega-PR volgt op verzoek.

- **Tier-1 prompt-budget 512000: full coverage bewezen (2026-10-04, run
  37218058880, COVER-OK):** de vorige PR #28-review was partieel (26/30
  bestanden geskipt, "Review coverage"-waarschuwing) door
  `config.max_model_tokens: 128000` — pr-agent's PROMPT-budget, niet de
  model-limiet; het model heeft 1M context. Nu 512000 (pr-piet `7351d69`):
  prompt 31k → 154k tokens, runtime KORTER (8m15s vs 9,5 min), finish=stop,
  review-state `complete: true, excluded_files: []`. Kanttekening: de
  verdict wisselde mee (0 blocking, 1 non-blocking UNCERTAIN) — de blocking
  race-bevinding uit de partiële run verdween in de full run; die thread
  bekijkt de guardian-agent alsnog. Verdict-gradering klopte: COMMENTED,
  nooit APPROVE.

- **Model-switch per operator-instructie (2026-10-04, `1b2f698`): tier-1 =
  z-ai/glm-5.3-flash, tier-2 = z-ai/glm-5.3; beide input-budget 1M
  (max_model_tokens + custom_model_max_tokens 1048576), output ongem
  builtin (caps verwijderd → provider-max).** Live bewezen op guardian PR
  #28: GLM-T1-OK (run 37219744417: 2m17s, prompt 151.501, completion
  2.124, reasoning 2.351, finish=stop; clean → niets gepost per
  operator-beleid) en GLM-T2-OK (run 37220309448: 13:24, prompt 151.501,
  completion 48.186, formele review COMMENTED 0 blocking / 1 non-blocking
  met marker op regel 2). glm-5.3-flash was ~14x zuiniger en 5x sneller
  dan deepseek-v4.1-flash op dezelfde PR. Vangnetten blijven: ai_timeout
  900s, rode-run fail-safe, en (nu écht op beide tiers) de reasoning-cap.
- **CORRECTIE reasoning-cap-attributie (2026-10-04, `26823c4`):** de
  eerdere attributie ("[config].reasoning_max_tokens is dode config; de
  fork leest de cap uit [openrouter]") is omgekeerd: de fork past
  `[openrouter]`-caps alléén toe op openrouter-geroute modellen; onze
  `openai/`-prefix (harde regel 5) loopt via de openai/-compat-patch die
  `config.reasoning_max_tokens` (env) leest. Hard bewijs: tier-2-run met
  [openrouter]=32000 in de toml → geen "Applying reasoning budget"-regel
  en 47.437 reasoning-tokens; tier-1 (env-key) → wél de logregel.
  `[openrouter]`-sectie verwijderd uit de toml (dode config voor onze
  routing); tier-2 env heeft de key nu ook. Volgende /review2 toont de
  logregel als bevestiging.

- **Progress-comments onderdrukt (2026-10-04, `ae088db`):** operator-ergernis
  "nutteloze 'Preparing review...'-post" — dat is pr-agent's transient
  progress-comment (de fork-code noemt hem letterlijk; hij staat de héle run
  zichtbaar en wordt pas in de finally verwijderd). Fix:
  `config.publish_output_progress: "false"` op beide tiers; de 👀-reactie op
  het commando blijft. De candy-guide-comment (verdere onderdrukking via publish_output=False)
  is een rewiring nodig: propagate_tool_errors (rode run via exit-code, de
  fail-comment verdwijnt dan) + JSON-gebaseerde clean-detectie (de
  guide-comment-grep vervalt) + E2E. Notitie: de 18 lege m0nk111-reviews
  op guardian PR #28 zijn NIET van pr-piet (eigen gpt-6.1-sol/bridge
  tooling; submitted reviews zijn niet deletebaar, alleen dismissable).

- **Zakelijke template live (2026-10-21, `8b5040c`):** afronding van de
  candy-onderdrukking. Geverifieerd in de fork-code (her-clone):
  `github_action_output(data, 'review')` (pr_reviewer.py:1126) hangt
  NIET aan `publish_output` - alleen aan `github_action_config.enable_output`
  (staat al aan) -> de review-JSON blijft komen. De clean-path returnt
  netjes (exit 0) met JSON al eerder geemitteerd; de fail-comment wordt
  gesuppreesd door dezelfde gate, dus de rode run komt nu via
  `config.propagate_tool_errors: "true"` (tool raise -> handle_request
  False -> _action_status.failed -> SystemExit(1) - keten regel voor regel
  nagekeken). Workflow: beide tiers `config.publish_output: "false"`
  (doodt guide/persistent/progress/fail-comments; "Preparing review..."
  staat op regel 320 achter dezelfde gate, dus de losse
  publish_output_progress-regel is overbodig en verwijderd) +
  propagate_tool_errors. `detect_review_clean.py` omgebouwd naar
  JSON-modus (strict fail-closed; de step-output bevat de BINNENSTE
  review-dict - zelfde tolerantie als submit_review.extract_key_issues).
  48 tests groen (7 nieuwe detect-tests). E2E op pr-piet-test PR #24
  (findings) + #25 (clean) via /review na het snapshot-race-venster.

- **Model per review: `/review=<model>` (2026-10-25, `5a9f9ac`).**
  Operator-wens: "pr piet zou per /review=<modelid> moeten kunnen werken".
  Bron van de ids: `guardian-llmprovider-gateway/data/modelfetch.txt` (276
  entries over 10 route-prefixen). Ontwerp:
  (1) `config/models.allowed.yaml` = beleidspoort voor harde regel 1
  (alleen open-weights; closed-weights/presets/failover/embeddings bewust
  weggelaten);
  (2) `scripts/parse_review_command.py` parset de comment, normaliseert
  route-prefixen (`openrouter/`, `ai-kvm2-local/`, `nvidia/`, `openai/`) en
  weigert onbekende ids met exit 3 -> rode run + `::error::` (geen stille
  terugval);
  (3) **CORRECTIE (zelfde dag, na E2E):** de eerste opzet herschreef de
  event-payload (`scripts/rewrite_event_command.py`) — dat kan per definitie
  NIET: actions/runner hermaterialiseert `event.json` vóór élke action-step
  (`ExecutionContext.WriteWebhookPayload`), en `GITHUB_EVENT_PATH` is een
  gereserveerde runner-variabele die een step-`env:` niet overschrijft. Beide
  routes zijn gemeten (run 40233040959: rewrite meldde `rewritten=true`, de
  action antwoordde alsnog `Unknown command: review=z-ai/glm-5.3`). De fix zit
  daarom in de FORK (`m0nklabs/pr-agent` `7117128f`): `_run_command` stript de
  `=<waarde>` van het eerste token zodat kaal `/review` overblijft; het model
  komt NOOIT uit de comment-tekst maar uit de gevalideerde `config.model`
  env (anders omzeilt een comment de allowlist). Het rewrite-script + zijn
  tests zijn verwijderd (anti-legacy). De fork documenteerde deze runner-les
  al bij de `/review2`-patch van 2026-10-03 — ik had die noot moeten lezen
  vóór ik begon.
  `--expect review|review2` houdt de tiers gescheiden.
  (4) Zichtbaarheid: het echte model in de review-body
  (`head · model · counts`), de status-thread (`--detail`) en de
  run-summary; de check-naam blijft de label-input, want job-namen worden
  vóór de stappen geëvalueerd.
  62 tests groen (14 nieuwe parser-tests). E2E op pr-piet-test PR #26.
- **deepseek-harness caller: startup_failure verklaard en gefixt
  (2026-10-25, `47d1384` in deepseek-harness).** De caller die ik op
  2026-10-24 installeerde, gaf `startup_failure` met 0 jobs. Oorzaak: de
  reusable workflow declareert `secrets: GUARDIAN_API_KEY: required: true`,
  en de caller gaf geen `secrets:`-blok mee — GitHub valideert dat vóór de
  job-creatie, dus geen job, geen log. Alle bestaande callers hebben dat
  blok wel. Fix: `secrets: GUARDIAN_API_KEY: ${{ secrets.GUARDIAN_API_KEY }}`.
  Les: een caller zonder secrets-blok faalt onzichtbaar (geen annotation via
  de REST API, alleen op de runpagina).

- **Duplicaat-reviews + orphan-status-thread gediagnosticeerd en gefixt
  (2026-10-25, `242c25e`; aanleiding: operator-vraag "waarom staan hier 4
  antwoorden ipv 1, op 1 /review?" bij caretaker-llamacpp PR #16).**
  Feiten uit de API: 1 menselijke `/review`-comment (22:29:10), daarna TWEE
  runs — `pull_request` 40240410945 (22:29:12) en `issue_comment` 40240411424
  (22:29:13) — beide `success`, beide postten een formele review (22:30:29 en
  22:30:36) en een statuscomment (`posted 6404293968` / `posted 6404294004`).
  Oorzaak: de caller zet `${{ github.event_name }}` in de concurrency-groep
  (bewuste keuze 2026-08-30 om cancellatie van de auto-review te voorkomen) →
  twee groepen → geen serialisatie. Tweede fout erbovenop:
  `find_status_comment` koos de nieuwste-op-`updated_at`, dus run A's
  eind-upsert landde op B's comment en A's eigen comment bleef permanent op
  "review in progress" staan (`updated 6404294004` in A's log).
  Fixes: (1) `submit_review.py --dedupe-window-minutes` (default 15) slaat een
  review op dezelfde head binnen het venster over; (2) `upsert_status_comment.py`
  kiest de OUDSTE marker-comment en verwijdert de overige (één thread per PR).
  E2E pr-piet-test PR #27: auto-review + `/review` → 1 review, 1 comment,
  logregel "head b3f0c191 is 1.6 min geleden al gereviewed ... duplicaat
  overgeslagen". Caretaker #16 orphan opgeruimd (`duplicaten opgeruimd:
  [6404294004]`). 69 tests groen.

- **Tier-1 default model → `deepseek/deepseek-v4.1-flash-1017` (2026-10-25,
  `2440d4c`; operator-besluit "zet de /review default model op ds v4.1 flash
  1017").** Gewijzigd: `model_tier1` default → `openai/deepseek/deepseek-v4.1-flash-1017`
  en de cosmetische `model_tier1_label` → `deepseek-v4.1-flash-1017` (check-naam
  wordt `Review tier 1 (deepseek-v4.1-flash-1017)`). Model vooraf live
  geverifieerd tegen de gateway (`GET /v1/models` met de pr-piet-key, 276
  modellen): `openrouter/deepseek/deepseek-v4.1-flash-1017`, max_context
  1048576. De bestaande caps blijven geldig (`custom_model_max_tokens` 1048576,
  `reasoning_max_tokens` 32000, `max_model_tokens` 1048576).
  **Belangrijk: geen enkele caller overschrijft `model_tier1`** (alleen
  `single_call_review: true`), dus deze ene wijziging werkt org-breed — 49
  repos, geen caller-updates nodig. Tier 2 blijft `z-ai/glm-5.3`.
  Ook bijgewerkt: `config/.pr_agent.toml` (stale `model`-regel stond nog op
  deepseek-v4-flash-0731), README-tabel, AGENTS.md harde regel 1 + architectuur.
  E2E pr-piet-test PR #28 (run 40314013305, success): job-naam
  `Review tier 1 (deepseek-v4.1-flash-1017)`, log
  `Generating prediction with openai/deepseek/deepseek-v4.1-flash-1017` +
  `reasoning.max_tokens=32000`, `finish_reason: stop` (geen lege content),
  review-body `head 4f03a5e3 · model deepseek/deepseek-v4.1-flash-1017 · 1 blocking`,
  status-thread met hetzelfde model. 69 tests groen.

- **Modelpoort wordt actor-gescoped: @m0nk111 mag alles wat de gateway
  serveert (2026-10-26, `68b2b07` + `43566df`).** Aanleiding: operator postte
  `/review=github-copilot/openai/gpt-6.1-sol` op oelala PR #211 en kreeg een
  rode run ("model ... is not allowed") + géén 👀 op zijn comment, en vroeg
  daarna: "allowlist? alles wat guardian serveert is allowed voor @m0nk111".
  Onderzocht en vastgesteld:
  * De 👀 komt van **pr-agent zelf** (`github_action_runner.py:404` →
    `add_eyes_reaction`), dus pas als de action écht start. Elke vroege fout
    (allowlist, pr-state) gaf dus géén ontvangst op de comment. Nu zet de
    workflow zelf een 👀 vóór de model-poort (GitHub dedupliceert per user per
    reactie, dus nooit dubbel).
  * Gateway-adressering: `/v1/models` levert **volledige route-ids**
    (`github-copilot/openai/gpt-6.1-sol`); litellm zet er `openai/` voor en
    stript het weer. Mijn eerste test (`openai/github-copilot/...` direct naar
    de gateway) faalde met "invalid model ID" — dat was mijn fout, niet die van
    de gateway.
  * Nieuwe poort in `parse_review_command.py`: `--actor` +
    `--unrestricted-actors` + `--catalog-url`. Voor @m0nk111 wordt het id
    gevalideerd tegen de LIVE catalogus (nooit stale); anderen blijven op de
    open-weights-allowlist. Resolutie: exact → langste-suffix → route-voorkeur
    (lokaal > copilot > metered). Catalogus onbereikbaar → fail-open met
    warning (de modelcall is zelf even luid).
  * **Bug onderweg:** de copilot-bridge gaf
    `UnsupportedParamsError: ... doesn't support temperature=0.2 while
    reasoning is active. Only temperature=1`. Opgelost met een
    route-afhankelijke `temperature`-output (1 voor `github-copilot/`, 0.2
    elders) die als `config.temperature` env meegaat.
  E2E pr-piet-test PR #29 (run 40316293519, success): resolutie-log
  `resolved to gateway id 'github-copilot/openai/gpt-6.1-sol' (actor @m0nk111)`,
  action `Generating prediction with openai/github-copilot/openai/gpt-6.1-sol`,
  `temperature=1`, review-body `head bede5447 · model github-copilot/openai/gpt-6.1-sol`,
  👀 op de comment. 79 tests groen.
  **Losse waarneming:** dezelfde dag faalde de tier-1 default één keer met
  `RateLimitError: Provider returned error` (OpenRouter) — de nieuwe default
  hangt aan OpenRouter's rate limit; een minuut later werkte hij weer.

- **"Maar geen reactie" op /review-commands (2026-10-26, `5a4b064` →
  `7125d8d`; aanleiding: oelala PR #211, twee commands zonder enige reactie).
  Vier oorzaken, allemaal bewezen en gefixt:**
  1. *Cancel zonder receipt:* de tweede commando-run cancelt de eerste
     (cancel-in-progress in de caller), die dan niets achterlaat. Fix: de
     👀-ontvangst stap. Drie pogingen nodig:
     (a) tier-1-stap kwam ná de door GitHub voorgehoiste docker-build
     (~30 s) — te laat;
     (b) verplaatst naar de map-job (geen docker-action, ~30 s eerder), maar
     de inline heredoc brak de YAML-inspringing — workflow kapot op main
     (`f474d84`), direct gerepareerd met een echt script
     `scripts/post_eyes_reaction.py` (`2c2b730`);
     (c) het script draaide vóór de pr-piet-clone (file-not-found) — alle
     drie de stappen deterministisch ná hun clone herbouwd (`7125d8d`).
  2. *HTTP 403 "Resource not accessible by integration"* op de reactions-POST
     met GITHUB_TOKEN + issues:write. Mijn hypothese `reactions: write` als
     workflow-permission was FOUT — die key bestaat niet (GitHub verwierp de
     hele workflow, runs met 0 jobs). Werkelijke wet: issue-comments op een
     PR zijn voor reactions gecontroleerd tegen **pull-requests: write**
     (`35e0e74`). Bewezen: met die permission landt de 👀, ook op een
     geannuleerde run.
  3. *Dedupe was model-blind:* een copilot-review werd geblokkeerd door een
     verse deepseek-review op dezelfde head. Fix: dedupe slaat alleen over
     bij het ZELFDE model (`model_in_body`); een andere model = bewuste
     second opinion, post gewoon (`5a4b064`).
  E2E op pr-piet-test PR #31, exact het operator-scenario:
  - /review=copilot + 12 s later /review → eerste run gecancelled MAAR beide
    comments hebben 👀 van github-actions[bot];
  - 13:12 /review (deepseek) → "head cd2dd519 is 6.8 min geleden al
    gereviewed ... duplicaat overgeslagen" (zelfde model, geduped);
  - 13:17 /review=copilot → review 13:18:41 CHANGES_REQUESTED met
    `model github-copilot/openai/gpt-6.1-sol` (ander model, niet geduped).
  Les voor volgende agent: GitHub's workflow-permission-keys zijn strikt
  ('reactions' bestaat niet); reaction-POSTs op PR-comments vallen onder
  pull-requests: write; en een `|| true`-stap verbergt 403s — maak cosmetische
  stappen altijd verbeterd-uitvoerbaar (::warning::).

- **"Reviews lopen vast" dag 2: de reasoning-muur eindelijk ontrafeld
  (2026-10-27, commits `986dc24` → `fc67997` + fork `c8c068b7`/`0a3f865c`;
  operator-besluiten: "geen budgetten meer" + "deepseek houden, streaming
  bouwen").** Symptoom: 5 rode PR-Piet-runs op caretaker #15/#16 + guardian
  #33, telkens `Empty content in model response (finish_reason: length)` op
  deepseek-v4.1-flash-1017. Diagnose in vier lagen, elk met bewijs:
  1. *Dual-reasoning-params (glm-override):* `/review=z-ai/glm-5.3-flash`
     resolvet naar de openrouter-route; de fork attachte toen BOTH
     `reasoning_effort=medium` (generic branch) én
     `reasoning.max_tokens=32000` (openai-compat branch) → OpenRouter 400
     "Only one of reasoning.effort and reasoning.max_tokens". Probe
     bevestigde beide shapes. Fix fork `c8c068b7`: de budget wint, effort
     wordt overgeslagen.
  2. *Budget stikte het model:* budget 32000 knipte midden in de reasoning
     (caretaker #15: replay zonder budget redeneerde 34126 tokens en leverde
     wél content). Operator-besluit: ALLE token-budgetten eruit
     (`986dc24`) — `reasoning_max_tokens` én de ochtend-stopgap
     `max_output_tokens` uit beide tiers.
  3. *OpenRouter's onbekende default cap:* zonder expliciete max_tokens knipt
     OpenRouter zelf (282 s-cut gemeten). Fix `0f027eb`/`6da0efa`: één
     ROYALE output-backstop `max_output_tokens: 131072` (4× het grootste
     geobserveerde antwoord; vangnet, geen begrenzing).
  4. *De échte muur: OpenRouter's ~600 s non-streaming-limiet.* Met alle
     caps weg nog steeds leeg na 606 s (gateway-timeout uitgesloten:
     openrouter provider staat op 1200 s; de scaler is alleen een
     advies-API). Operator-keuze: streaming. De fork HAD al een
     streaming-pad (`_get_completion` + `_handle_streaming_response`) met
     twee gates; beide pogingen om ze te openen faalden
     traceerbaar: (a) toml-gate vereist custom_llm_provider — niet gezet
     (`b7b8059` zet `config.custom_llm_provider: "openai"`); (b) de gate
     checkt `kwargs["api_base"]`, maar onze api_base komt uit de
     OPENAI.API_BASE-env — never set in kwargs. Definitieve fix: fork
     `0a3f865c` maakt de statische streaming-lijst uitbreidbaar via
     `config.additional_streaming_models`; de workflow opt de drie
     tier-modellen in (`fc67997`).
  Status aan het eind van de sessie: caretaker #16 run `40525353582` draait
  ~16 min zonder empty-content (voorheen dood na 5-10 min) — de
  afwachtende verificatie is gedelegeerd (subagent). De 400-fix en de
  output-backstop zijn onafhankelijk bewezen (pr-piet-test #32: glm-override
  groen, deepseek groen, `max_tokens=49152`→`131072` op de wire).

- **Streaming bewezen op transportniveau, maar de faalmodus is model-gedrag
  (2026-10-27, slot).** Run `40525353582` (caretaker #16): streaming engaged
  (`Using streaming mode` 2×), calls van 764/698 s overleefden de 600 s-muur
  — en eindigden tóch op `finish_reason: length` met nul content: het model
  verbrandde het volledige output-budget (131072) aan reasoning bij ~171
  tok/s. `reasoning_effort=medium` (`c7f7ec1`,
  additional_reasoning_effort_models) wordt door OpenRouter voor dit model
  genegeerd — zelfde lege content (run `40531646316`, ref `c7f7ec1`).
  Totaaloverzicht van de dag op caretaker #15/#16: budget 32000 → leeg;
  budgetloos → leeg; 131072-backstop → leeg; effort=medium → genegeerd,
  leeg; streaming → transport OK, model-gedrag onveranderd. Één geslaagde
  run (12:06, `40501191718`) en één geslaagde replay (34126 reasoning-tokens
  + 3120 content) bewijzen dat het KAN — het is een non-deterministische
  reasoning-explosie op deze PR-class. Conclusie: deepseek-v4.1-flash-1017
  via OpenRouter is onbetrouwbaar voor reuzen-PR's, ongeacht parameterisatie.
  De gebouwde infrastructuur (streaming-pad, backstop, fork-guards) blijft
  staan — die is model-onafhankelijk correct.

- **Tier-1 default = `github-copilot/openai/gpt-6.1-sol` (2026-10-27,
  operator-besluit "maak sol maar de default voor /review"; commit `2eb088c`).**
  Aanleiding: deepseek-v4.1-flash-1017 faalde vijf keer op caretaker #16
  (25+ min, `finish_reason: length`, lege content) terwijl sol **dezelfde PR**
  in **2 min 17 s** volledig reviewde (run `40576834124`, review
  `5673744864`, CHANGES_REQUESTED, 1 blocking bevinding op
  `caretaker/comfy.py:577`). Bewust geaccepteerd: sol is **closed-weights** en
  factureert op de Copilot-abonnement-quota (harde regel 1 herschreven).
  De default gaat org-breed doorwerken — geen enkele caller overschrijft
  `model_tier1` — dus inclusief de automatische reviews in alle 49 repo's.
  **Temperatuur**: de parser leidt die af van de route
  (`github-copilot/` → 1, verplicht voor de bridge, anders 400); het
  default-pad doet géén catalog-resolve, dus `model_tier1` wordt letterlijk
  gebruikt. E2E-bewijs: run `40579528088` op caretaker #16 (kaal `/review`,
  geen override) → model-stap `model=openai/github-copilot/openai/gpt-6.1-sol,
  override=false, temperature=1`, job 20:36:45→20:38:37Z (**1 min 52 s**),
  review `20:38:29Z CHANGES_REQUESTED`.
  **Chunking-experiment teruggedraaid** in dezelfde commit: de combinatie
  prompt-budget 131072 + output-backstop 131072 faalde met `ValueError: The
  required prompt leaves no input capacity for <model>`; met een capabel
  model is chunking ook nergens voor nodig. De valkuil staat als waarschuwing
  in de workflow-comment zodat een volgende poging niet dezelfde fout maakt.

- **Seriële inhaal-sweep van gefaalde reviews (2026-10-27, operator-besluit
  "kan je sol ook alle failed reviews laten doen, niet allemaal tegelijk").**
  Inventarisatie: in plaats van runs af te lopen (workflow-ID's zijn per repo
  verschillend — een scan met één hardcoded ID mist repo's) is de
  **status-thread** de betrouwbare bron: die zegt letterlijk "review failed".
  Van alle open PR's in de repos met PR-Piet-faalruns bleken er precies drie
  een gefaalde review te hebben (de rest stond op "findings" = geslaagd).
  Daarna strikt serieel (één tegelijk, wachten op `completed`, dan pas de
  volgende), met een timeout van 25 min per PR:

  | PR | head | resultaat |
  |---|---|---|
  | caretaker-llamacpp #15 | `b44166dc` | sol, CHANGES_REQUESTED, 2 blocking (~4,5 min) |
  | guardian-llmprovider-gateway #33 | `738e7766` | sol, CHANGES_REQUESTED, 2 blocking (~3 min) |
  | oelala #218 | `f6e58f2e` | sol, COMMENTED, geen bevindingen (~2 min) |

  Alle drie op de juiste head, alle drie met `model github-copilot/openai/
  gpt-6.1-sol` in de review-body; status-threads bijgewerkt. Geen APPROVE
  (harde regel 8). Lessen: (1) de status-thread is de goedkoopste en meest
  betrouwbare faal-detectie, niet de runs-API; (2) `gh api --jq` met `--arg`
  in een `while`-lus faalde stil (review-telling werd "?"), dus verifieer
  resultaten altijd apart na de sweep.

- **"Reviewt PR-Piet hier?" — nee, en waarom 15 private repo's stil stuk waren
  (2026-11-07, operator-vraag over lastsync PR #3).** `lastsync` had geen
  `.github/workflows` en dus geen caller: een `/review`-comment deed niets.
  Caller geïnstalleerd op operator-instructie ("laat het werken" — bewuste
  uitzondering op harde regel 9). Daarna faalde de review met
  `401 Invalid API Key`. Uitspitten:
  1. De key zelf was gezond (HTTP 200 op `/v1/models` én chat).
  2. De gateway-log toonde `invalid_api_key` met fingerprint `b843d3301351`
     — die hoort bij **geen enkele** van de 42 geregistreerde keys
     (sha256[:12]-vergelijking + admin-API `/api/keys`).
  3. Een tijdelijke diagnostic-workflow in de doel-repo (alleen lengte +
     fingerprint, nooit de waarde): `GUARDIAN_API_KEY` is **LEEG**. Ook
     `GH_PAT` en `OPENAI_API_KEY`: leeg. Een repo-level testsecret kwam wél
     door (`len=15`).
  4. Zelfde diagnostic in het publieke `pr-piet-test`: org-secret komt daar
     **wel** door (`len=40`, juiste fingerprint).
  **Oorzaak: de org zit op het gratis plan; org-secrets met
  `visibility=all` worden daar niet aan private repo's geleverd.** Repo-level
  secrets werken wel. Fix: repo-secret `GUARDIAN_API_KEY` gezet in alle 15
  private m0nklabs-repo's met een caller; `lastsync` geverifieerd — review
  gepost (run `42419073349`, `COMMENTED`, head `2932e8f4`).
  Lessen: (a) een lege key geeft `invalid_api_key` met de fingerprint van een
  niet-bestaande key — niet "API Key required", dus de foutmelding wijst niet
  naar het echte probleem; (b) vergelijk een **publieke** repo als controle
  voordat je GitHub de schuld geeft; (c) de twee verschillende fingerprints
  waren twee bronnen: een 5-minuten-poller (`2dc9fe1bc70b`, niet van ons) en
  onze modelcall (`b843d3301351`).
  Opgeruimd: test-secret `ZZTEST`, beide diagnostic-workflows.

## 2026-11-08 — lege diff: "niets te reviewen" i.p.v. "review failed"

- **Trigger:** `m0nklabs/lastsync` PR #6 wijzigt alleen `.gitignore`. pr-agent
  filtert dat bestand weg (`Filtered out files with invalid extensions`), de
  diff is daarna leeg, en de run werd ROOD zonder enige review (4 runs,
  status-thread "review failed").
- **Eerste laag:** `/describe` faalde op de lege diff
  (`Description chunk 1 returned no prediction` → `raise chunk_errors[0]`) en
  `_run_auto_tool` re-raised alles behalve `IncompletePullRequestFilesError`,
  dus de action-stap stierf **vóór** de review. Fix (fork `e0d6857`):
  `_run_auto_tool(..., fatal=False)` voor `PRDescription` en
  `PRCodeSuggestions`; `PRReviewer` blijft fataal (harde regel 2).
- **Tweede laag (pas zichtbaar na de eerste fix):** de reviewer zelf doet
  hetzelfde — `pr_reviewer.py` gooit `ValueError("No PR diff fits the
  /review request")` bij een lege diff. Fix (fork `279f238` + pr-piet
  `b3826f7`): een lege diff is **geen** model- of reviewfout. De fork levert
  een schema-geldige no-op review met `no_reviewable_files: true` (nieuw
  optioneel veld op het `Review`-model — `extra="forbid"` blijft intact,
  dus geen truc via een bestaand veld), `key_issues_to_review: []`.
  pr-piet rendert daar "PR-Piet review — nothing to review" van, verdict
  blijft COMMENT (nooit APPROVE), exit 0, status-state `skipped` →
  "PR-Piet — nothing to review". Tier 2 slaat over (`no_reviewable` in de
  job-outputs), want één no-op review is genoeg.
- **Les:** een exception die tijdens de action-stap opduikt, doodt in deze
  stack de héle stap — alle tools zitten in één `run:`. Elke "tool X faalt"
  is dus in eerste instantie "geen review", ongeacht X. Bij een rode run
  zonder review: kijk altijd welke tool als *eerste* faalde, niet naar de
  tool die je verwachtte.
- **Les 2:** `.gitignore`/lockfiles/gegenereerde code leveren legitiem een
  lege diff op. Onderscheid "niets te reviewen" (groen) van "model/gateway
  faalde" (rood) — harde regel 2 gaat over dat tweede.

- **Vervolg op dezelfde dag — de converter las de verkeerde vorm.** De eerste
  live run (`lastsync` #6, review `5817619152`) was groen en de statuscomment
  was goed, maar de **review-body** zei "no findings" i.p.v. "nothing to
  review". Oorzaak: `_no_reviewable_files()` verwachtte
  `{"review": {"no_reviewable_files": ...}}`, terwijl de action de review-JSON
  **vlak** schrijft (`key_issues_to_review` / `no_reviewable_files` op
  top-level). `extract_key_issues()` had die fallback al
  (`review_data.get("review") or review_data`), de nieuwe helper niet — en de
  unit-test gebruikte de geneste fixture, dus die stond groen op een vorm die
  productie nooit levert. Fix `2a339a2`: dezelfde fallback, en de tests dekken
  nu **beide** vormen met de vlakke vorm als primaire fixture.
- **Les:** bij een nieuw veld in de review-JSON nooit een vorm aannemen — kijk
  in het `REVIEW_JSON:`-regel van een echte run. Genest én vlak komen beide
  voor, dus élke lezer van die JSON heeft de `or`-fallback nodig. Een test op de
  verkeerde vorm is erger dan geen test: het geeft valse dekking.

## 2026-11-09 — PR-Piet beoordeelde een charter in plaats van de diff

- **Trigger:** operator zag in `m0nklabs/lastsync` PR #7 de zin "After 24 hours,
  the rule permits merging without addressing that feedback" en zei terecht dat
  dat niet klopt én dat PR-Piet dsh-interne regels niet hoort te verkondigen.
- **Wat er echt gebeurde (erger dan de melding):** PR #7 wijzigt **één** bestand
  (`.agents/skills/unreal-execution-routing/SKILL.md`). De review gaf
  CHANGES_REQUESTED met een blokkerende `[verified-bug]` op **`AGENTS.md:86`** —
  een bestand dat niet in de PR zit. De geciteerde merge-regel staat daar
  helemaal niet: `grep -niE '24 hour|merg|outstanding review' AGENTS.md` op de
  PR-head (`270962f7`) geeft **nul** treffers. Het model heeft de tekst dus
  verzonnen en aan een bestaand pad+regelnummer gehangen.
- **Oorzaak (twee, beide in onze eigen config):**
  1. pr-agent injecteert `AGENTS.md` als `repo_context_files`
     (`repo_context_max_lines: 300`, default branch) — 300 regels charter in
     élke prompt.
  2. Onze `extra_instructions` zei letterlijk: "Treat them as binding house
     standards; a diff that violates one is a finding, so cite the rule you rely
     on." Dat nodigt uit tot een **audit van het beleid** in plaats van van de
     wijziging.
- **Fix (6f66b84):** PROJECT STANDARDS gebruikt huisregels nu alleen om te
  beoordelen of de GEWIJZIGDE code ze schendt; de regelbestanden zijn nooit
  reviewdoel en beleid/merge-regels worden niet als eigen advies herhaald.
  Plus een harde **ANCHOR**-regel: elke bevinding moet naar een bestand+regel
  wijzen die de PR wijzigt; een probleem buiten de changed set mag hooguit als
  context genoemd worden.
- **Les:** "context" en "reviewdoel" zijn niet hetzelfde. Zodra je een model
  beleidsdocumenten geeft én zegt dat overtredingen bevindingen zijn, gaat het
  de documenten beoordelen — en dan is een verzonnen citaat één stap verder.
  Elke instructie die een model naar een *bron* laat kijken, heeft een expliciete
  grens nodig over wat het daarover mag beweren.

## 2026-11-11 — Een bot-comment doodde de review (concurrency-groep)

- **Symptoom:** PR-Piet PR #3 (`ci/codecov-coverage`) had géén review, terwijl
  de auto-review op `opened` wél gestart was (run `42912159328`, 22:11:07Z).
- **Spoor:** die run eindigde na 54 s als `cancelled`, om 22:12:01Z — zes
  seconden nadat run `42912177713` (issue_comment, 22:11:55Z) ontstond. Die
  tweede run was zelf `skipped`, want getriggerd door een **codecov[bot]**-
  comment en de caller-guard `github.event.sender.type != 'Bot'` sloopt hem.
  Netto: de review werd geannuleerd door een run die daarna niets deed. Geen
  foutmelding, geen status-thread — de PR bleef gewoon ongereviewd.
- **Oorzaak:** de caller van pr-piet zelf gebruikte nog de oude groep
  `pr-piet-<nummer>`, zónder `github.event_name` en zonder de `-nc-`-tak. Een
  comment en een pull_request-run belanden dan in dezelfde groep, en
  `cancel-in-progress: true` laat de nieuwste winnen.
- **Schaal:** 29 van de 30 callers hadden de juiste vorm al (met `event_name`
  én `-nc-<comment-id>` voor niet-commando comments); alleen `m0nklabs/pr-piet`
  was achtergebleven. Fix dus lokaal, geen org-brede uitrol nodig.
- **Fix:** `09deebb` — groep gelijkgetrokken met de andere 29.
- **Verificatie (2026-11-11):** test-PR #39 in `pr-piet-test`: auto-review op
  `opened` (09:06:02Z) plus een niet-commando comment 31 s later. Beide runs
  liepen **gelijktijdig**; de review-run eindigde `success` met 1 review
  (`no findings`). Daarna `/review` op pr-piet #3: 1 review, `COMMENTED`,
  status "findings". Test-PR gesloten, branch verwijderd, clone opgeruimd.
- **Les:** een `concurrency`-groep die alleen op het PR-nummer keyt, laat élk
  event op die PR elkaars werk cancellen — inclusief events die daarna door een
  guard geskipt worden. Wie een guard toevoegt (`sender.type != 'Bot'`), moet
  die guard óók in de concurrency-groep verwerken, anders is de cancel de
  echte uitkomst en de skip alleen decor.

## 2026-11-17 — Eerste externe fork-PR: secrets onthouden werkt, en de PR is ronduit kwaadaardig

- **Symptoom:** oelala run 44049486477 rood, 16x `Invalid API Key`, `GUARDIAN_API_KEY` leeg in de env. Map-job (zonder secrets) groen op runner-3.
- **Oorzaak (observeerbaar):** PR #258 is een **fork-PR** van externe contributor `badsi2177` (`badsi2177/oelala`). GitHub levert bij pull_request-events van externe forks bewust géén secrets aan workflows. Dit is de allereerste externe fork-PR sinds de stack bestaat (journal 2026-08-30: "0 fork-PRs in 435 gescalede PRs") — het eerder uitgestelde GitHub App-ontwerp was dus terecht uitgesteld, en de faal-safe (harde regel 2: rood, geen stille degradatie) werkte exact zoals ontworpen.
- **Inhoud van de PR is het echte verhaal:** `.github/c211-probe.py` (+109) vraagt IMDSv2-tokens (169.254.169.254), GCP-metadata-tokens en Azure IMDS-tokens, en POST't hostname/id/nvidia-smi/runner-env naar een **publieke ntfy.sh-topic** (`out['_exfil']='ok'`). De body noemt het "read-only diagnostics". Klassieke credential-probing tegen self-hosted runners, vermomd als diagnose. `.github/workflows/gpu-tests.yml` (+2) bedraadt het op de GPU-pool.
- **Handelswijze:** niets gemerged, niets gekeurd, geen review gesimuleerd; alleen de inhoud gelezen voor diagnose en een security-alert op het agent-board naar de operator (board seq 290). Aanbeveling meegegeven: PR sluiten + repo-instelling "Require approval for all external contributors".
- **Lessen:** (a) fork-PR-secrets-deny is de effectieve eerste verdedigingslijn en faalt *luid* — precies goed; (b) een PR-body kan liegen; lees de diff, niet de beschrijving; (c) self-hosted runners + externe fork-PRs is een standing risico dat één instelling afdoet, niet workflow-code.

## 2026-11-18 — YAML-robustheid gefixt (voorstel 2, operator-goedgekeurd) + een lessen-cascade

- **Opdracht:** "fix het" op de tweemaal waargenomen parse-faal (suggested_fix-
  block-scalar met dedented content). Operator-goedkeuring 2026-11-18 ~13:07.
- **Fork-patch** (m0nklabs/pr-agent, uiteindelijk `d66813a1`): fallback
  "re-indent dedented block-scalar content" — herkent alleen bekende
  schema-keys en lijstitems als legitiem scalar-einde; élke andere dedented
  regel schuift terug op de gevestigde content-indent. Gebruikt alleen als
  hij werkelijk parset, dus een foutieve reparatie kost precies één fallback.
  - **Eerste poging `bc5bf58f` stond te vroeg in de keten** en veranderde de
    output van de zevende fallback (adding-indent) — 2 CI-tests braken
    (test_try_fix_yaml::test_no_initial_yaml, ::test_wrong_indentation_code_
    block_scalar). Mijn fout: ik had lokaal de yaml-testen gedraaid maar de
    try_fix_yaml-suite niet. De CI ving het; amend naar d66813a1 met de
    reparatie als LAATSTE redmiddel (vóór de encodings-fallback).
  - **CI-delta bewezen door bewaker-subagent:** Build-and-test 13→11 failed,
    het verschil is exact de 2 patch-gebroken tests (terug groen), de
    overige 11 zijn de pre-existing rode set (ook op 279f2382 rood). Beide
    productie-faalfragmenten (guardian #106, hungryfoodtool #18) replayen
    gerepareerd; 6 nieuwe unittests; 81 yaml-gerelateerde tests groen.
- **Blind-vlek-fix** (pr-piet `895e1f9`): submit_review.main() met gar geen
  signaal (geen JSON, geen verse/stale review, geen failure-comment) exittte
  stil rc 0 — groene run zónder review bij een parse-faal op een éérste
  review. Nu rc 3 (rode workflow). --no-body houdt het oude no-op-gedrag.
  pr-piet-suite 68/68 groen (3 nieuwe tests).
- **Productie-verificatie-routes:** PR #18 bleek al gemerged (guard skipte
  mijn /review — run 44304398830 groen in 45 s zonder modelcall). Sandbox-
  PR pr-piet-test #40 (code-zware TS-diff) draaide WEL het nieuwe image
  (bc5bf58f, from-source-bouw bewezen in de log) maar de modeloutput was
  die keer netjes — fallback 1.6 grijpt alleen bij een faalvorm. Conclusie:
  de fallback-tak zelf is deterministisch bewezen via de replays en
  unittests; productie draait de patch zonder regressies (CI-delta = 0).
  Test-PR gesloten, branch verwijderd.
- **Lessen:** (a) run bij een keten-wijziging de VÓÓLIGE betrokken suites,
  niet alleen de nieuwe: de zevende fallback en fallback 1.6 lossen
  dezelfde faalvorm op verschillende manieren op — volgorde is betekenis.
  (b) Een geforceerde push op main van een actief gebouwde fork is toegestaan
  hier (eigen fork, geen gebruikers), maar de CI-delta moet dan expliciet
  bewezen worden — precies wat de bewaker deed. (c) "Niets kapot = niets
  repareren" bleef in stand: de pre-existing 11 CI-failures van de fork
  zijn geraakt maar NIET gefixt — dat is een aparte beslissing voor de
  operator, geen free-riding op deze opdracht.

## 2026-12-19 — Copilot-quota opnieuw op: tier-1 org-breed terug naar glm-5.3-flash

- **Feit (observabel):** de Copilot-bridge gaf sinds 2026-12-18T22:54:09Z HTTP 402
  "Payment Required" met `quota_exceeded` ("You have exceeded your monthly
  quota"; retry-after 2027-01-01T00:00:00, reset `2027-01-01`) voor
  `github-copilot/openai/gpt-6.1-sol`. Quota-snapshot-header: plan
  `individual_max`, `premium_interactions` entitlement 20.000 + 2.000 overage,
  `credits_used` 22.496, `quota_remaining` -2.496,5, `percent_remaining` 0.
- **Verbruik (copilot-api sqlite, beide hosts):** 1.369 requests van 1 t/m
  18 dec, 48,3M tokens. Zwaarste dagen: 9 dec (351 calls, waarvan 191
  `gpt-6.1-sol` uit de temperatuur-probe in de gateway-workspace), 8 dec (106),
  16 dec (105), 18 dec (104). Geen loop; gateway-route-log sinds 5 dec: 1.261
  pogingen — 1.047 `pr-piet` (83%), 208 `deepseekharness`, 6 overig.
- **Beslissing (operator, 2026-12-19):** org-breed terugvallen op
  `openai/z-ai/glm-5.3-flash`: `model_tier1` default en `model_tier1_label`
  default in `reusable-pr-piet.yml`, conform de charter-procedure.

## 2026-12-19 — Tier-1 default → deepseek-v4.1-flash-1214 op reasoning_effort=max

- **Beslissing (operator, 2026-12-19):** "kunnen we deepseek 1214 gebruiken als
  default reviewer? en dan monitoren of het goed werkt?" + "wel op max effort
  zetten". Model live geverifieerd tegen de gateway (`GET /v1/models`, 231 ids):
  `openrouter/deepseek/deepseek-v4.1-flash-1214`; rooktest met de pr-piet-key op
  `deepseek/deepseek-v4.1-flash-1214`, `reasoning_effort=max`, `temperature=0.2`
  → HTTP 200, `finish_reason: stop`.
- **Gewijzigd:** `model_tier1` default → `openai/deepseek/deepseek-v4.1-flash-1214`
  en `model_tier1_label` → `deepseek-v4.1-flash-1214`;
  `deepseek/deepseek-v4.1-flash-1214` in beide lijsten
  (`additional_streaming_models`, `additional_reasoning_effort_models`);
  `config.reasoning_effort: "max"` in de tier-1 env; allowlist
  `deepseek/deepseek-v4.1-flash-1214`; `.pr_agent.toml` model-regel; README,
  AGENTS.md en deze journal.
- **Risico om te monitoren:** de 1017-variant faalde in okt op reuzen-PR's met
  reasoning-explosie (`finish_reason: length`, lege content, 25+ min) — de reden
  dat gpt-6.1-sol default werd. 1214 met max effort op dezelfde faalmodus volgen
  (plus latency en verdicts).

### Addendum 2026-12-19 — temperature 1.0 (officiële DeepSeek-aanbeveling)

- Operator (2026-12-19): DeepSeek beveelt voor V4.1-Flash-1214 officieel
  `temperature: 1.0` en `top_p: 1.0` aan, ook voor coding/agentic taken.
- `scripts/parse_review_command.py: temperature_for()` geeft nu `1` voor
  model-id's die op `deepseek-v4.1-flash-1214` eindigen (default én override);
  `0.2` blijft voor de overige routes, `github-copilot/` blijft `1`.
- pr-agent stuurt geen `top_p` (grep in de fork: 0 treffers) → de
  provider-default 1.0 geldt; niets in te stellen.
- Tests: `test_deepseek_1214_default_uses_recommended_temperature_one`,
  `test_deepseek_1214_override_uses_recommended_temperature_one`,
  `test_deepseek_1017_override_keeps_the_low_temperature` (+ catalog entry).

### Addendum 2026-12-19 — reasoning_effort per model

- Operator: "kan dat niet per model ingesteld worden dan? sol moet altijd op
  medium draaien, 1214 altijd op max". Voorheen stond `config.reasoning_effort`
  als workflow-globale waarde (`max` sinds #29) in de tier-1 env; daarmee zou
  een terugwissel naar gpt-6.1-sol op max draaien in plaats van medium.
- `scripts/parse_review_command.py`: `reasoning_effort_for()` +
  `REASONING_EFFORT_BY_MODEL_SUFFIX` — `deepseek-v4.1-flash-1214` → `max`,
  `gpt-6.1-sol` → `medium`, overige → `medium`. De parser emit
  `reasoning_effort` naast `temperature`, voor default én override.
- Workflow: `config.reasoning_effort: ${{ steps.model.outputs.reasoning_effort }}`
  in beide tiers (tier 2 had de knop nog niet); de hardcoded `"max"` is weg.
- Tests: 1214 default/override → max; gpt-6.1-sol default/override → medium;
  overig → medium.

## 2026-12-24 — Antwoord-hint in de review-body: alleen een resolved thread wordt gelezen

- Aanleiding: oelala #325/#291 (Sluitpost/loop). De agent beantwoordde
  findings met losse issue-comments; de volgende PR-Piet-review herhaalde ze.
  Oorzaak: de fork leest alleen de laatste reply van een **resolved**
  bot-thread (`pr_reviewer.py:_load_dismissed_key_issues` →
  `review_finding_state.py:render_previous_findings`; prompt: "dismissed: ...
  Do not report it again unless the current code makes it worse"). Een issue
  comment komt nooit in de reviewer-prompt.
- De oelala-loop-doc (`docs/OELALA_LOOP.md`, regel 189) zei "reply on the
  thread with the evidence ... Leave the thread open for the human" —
  tegenstrijdig: een open thread telt niet. #291 deed het wél goed (reply in
  thread + resolved) maar er was daarna geen `/review` meer; #325's 4
  `[backlog] Degraded semantics`-threads (app.py:5016) hadden 0 replies.
- Fix: `ANSWER_HINT` + `<sub>`-regel onder de findings in
  `render_review_body()` (alleen bij findings), tests
  `test_answer_hint_is_shown_with_findings` en
  `test_answer_hint_is_absent_without_findings`. De hint staat in elke
  caller-review (49 repo's), ook zonder eigen doc.
- Overwogen, nog niet gebouwd: `/recheck`-commando (adjudicator kijkt de
  uitleg van de agent na en dismisset bij akkoord de eigen CHANGES_REQUESTED
  review via `PUT .../reviews/{id}/dismissals`); operator koos eerst de
  bestaande route (reply + resolve + `/review`).

## 2026-12-24 — Antwoord-contract deel 2: dismissed-threads waren uitgeschakeld in de PR-Piet-route

- Gemeten op m0nklabs/pr-piet #31: finding-thread beantwoord (m0nk111) en
  resolved (17:37Z), volgende review (17:39:50Z) herhaalde exact dezelfde
  finding. Oorzaak in de fork: `_review_finding_state_enabled()` keert bij
  `config.publish_output=false` (onze workflow, beide tiers) direct terug;
  `_load_dismissed_key_issues()` wordt dan nooit aangeroepen en de fallback
  `_load_pr_piet_findings_state()` → `render_previous_findings(state, max_chars)`
  kreeg geen dismissed-lijst. Tweede poort: `_iter_review_threads` eist de
  upstream-marker `<!-- pr-agent-key-issue-location: <12 hex> -->` op de
  root-comment, die onze inline comments niet hadden (alleen `pr-piet-tier`).
  Auto-resolved threads (resolve_threads-job, github-actions) tellen bewust
  niet: `resolvedBy.login` == agent-login wordt overgeslagen.
- Fix (twee PR's): m0nklabs/pr-agent #2 — fallback geeft
  `_load_dismissed_key_issues()` mee en `render_previous_findings` matcht een
  dismissed thread op path+body-fingerprint tegen een PR-Piet-markerfinding
  (ids zijn `path::header`, geen fingerprint); pr-piet #31 —
  `key_issue_location_marker()` in `scripts/submit_review.py` zet de marker op
  elke inline comment (formule = fork's key_issue_fingerprint +
  key_issue_location_fingerprint), en de `ANSWER_HINT` noemt dat een door
  PR-Piet zelf geresolvde thread niet telt.
- Gevolg voor caller-loops: reply in de thread + resolve door een account
  anders dan github-actions[bot] → volgende review ziet de finding als
  `dismissed` met de laatste reply in de prompt.

## 2026-12-24 — Patchless toegevoegde bestanden: inline threads (en dus reply+resolve) weer mogelijk

- Sluitpost meldde op oelala #292 (head 1a6b6c4): 0 inline threads op verse
  reviews; log "(3 inline thread(s) overgeslagen: locatie niet op toegevoegde
  diff-regel)". `pulls/292/files` geeft voor `scripts/audit_legacy_references.py`
  (status added, 6349 regels) `has_patch: null` / geen `patch`;
  `get_added_lines_per_file` leverde daarom een lege set en
  `filter_resolvable_comments` skipte alle comments. De findings stonden alleen
  in de `pr-piet-findings:v1`-marker: geen thread om in te replyen → geen
  dismissal.
- Geprobeerd op pr-piet-test#53 (6501-regelig toegevoegd bestand): de reviews
  API accepteert inline comments op zulke regels gewoon — losse comment op
  regel 100 en een review-bundle-comment op regel 6000, beide met `line` +
  `side: RIGHT` (`commit_id` verplicht). De blokkade was dus onze eigen filter.
- Fix: in `get_added_lines_per_file` telt een patchless `added` bestand als
  1..`additions` toegevoegd; een patchless `modified` bestand blijft geskipt
  (geen toegevoegd/context-onderscheid zonder patch). Tests:
  `tests/test_added_lines_patchless.py`.

## 2026-12-27 — Oude CHANGES_REQUESTED-reviews dismissen bij een niet-blokkerende review

- Aanleiding: Sluitpost/operator op m0nklabs/oelala #292 (head 85394c40): vijf
  opeenvolgende PR-Piet-reviews op die head met 0 blocking en 1-3 non-blocking
  findings (event COMMENT), alle threads beantwoord/geresolved, checks groen —
  maar reviewDecision bleef CHANGES_REQUESTED en mergeStateStatus BLOCKED door
  eerdere CHANGES_REQUESTED-reviews op oudere commits (laatste 6516008309 op
  21e23207). Gemeten: GitHub laat een ongedismiste CHANGES_REQUESTED-review
  blokkeren, ook na latere COMMENT-reviews; de oelala-ruleset "main gate"
  dismisset niet op push (dismiss_stale_reviews_on_push=false,
  required_approving_review_count=0).
- De 2026-11-29-optie A (APPROVE bij nul findings) sloot alleen het gat voor
  een volledig schone review; een review die non-blocking findings blijft
  vinden, komt nooit aan APPROVE en daarmee nooit los van de oude blokkade.
- Fix: `dismiss_stale_changes_requested` + `maybe_dismiss_stale_blocks` +
  `dismissal_allowed` in `scripts/submit_review.py`: na een geposte review met
  event != REQUEST_CHANGES en ongewijzigde head worden eigen (zelfde
  bot-account, id < nieuwe review-id) CHANGES_REQUESTED-reviews gedismist via
  PUT /pulls/{n}/reviews/{id}/dismissals met "Superseded by PR-Piet review
  <id> on <head>: no blocking findings". Gate (review-bevindingen op pr-piet#34):
  alleen een volledige, verse review mag een blokkade superseden —
  incrementeel (delta-only), fallback-body (state_ok false) en --keep-threads
  slaan de dismiss over; per review wordt de tier uit de
  `<!-- pr-piet-review-tier:N -->`-marker in de review-body gehaald (valt terug
  op de `pr-piet-tier`-marker op de inline comments voor oudere reviews;
  ongemarkeerd = tier 1) en alleen blokkades van dezelfde tier tellen — een
  tier-2 second opinion supersedt alleen tier-2 blokkades (hij kan zelf
  REQUEST_CHANGES posten, bv. via /review2), een tier-1 review raakt een
  tier-2 blokkade nooit aan. De review-body-marker bestaat omdat een tier-2
  review zonder inline comments (alle locaties onresolvable of de fallback-POST)
  anders geen tier had en als tier 1 gedismist zou worden (review 6521662978 op
  pr-piet#34). Uit review 6521782118 op #34: de tier-marker telt alleen als
  standalone regel (laatste wint; een finding die de literal quote telt niet),
  en alleen reviews met PR-Piets eigen `<!-- pr-piet-review:v1 head=<sha> -->`-
  marker mogen ooit gedismist worden (een andere workflow deelt de
  github-actions[bot]-login); de marker-append is een helper
  (`append_review_markers`) met eigen tests. Review 6521866459 op #34: de
  review-comments-fetch draait alleen nog als een kandidaat geen body-tier
  heeft (comment-zware PR's betalen niets als alle kandidaten hun tier in de
  body dragen), en de gate+aanroep is een module-level helper
  (`maybe_dismiss_blocks_for_review`) met een forwarding-test voor event,
  self_tier en de incremental-vlag. Review 6521924273 op #34: faalt de
  review-comments-fetch, dan worden alleen de kandidaten zonder body-tier
  overgeslagen — body-tier-kandidaten worden alsnog gedismist. Nooit fataal,
  nooit een humane review, geen dismiss bij REQUEST_CHANGES of verschoven
  head. Tests: tests/test_dismiss_stale_blocks.py.
- Zie de eerdere "overwogen, nog niet gebouwd"-notitie van 2026-12-24 (/recheck
  met dismissal); dit is de mechanische variant zonder adjudicator.

## 2026-12-29 — Describe-crash in de fork + statuscomment bij dedupe-skip

- **Fork-patch (m0nklabs/pr-agent #5, gemerged `a999cd0c9b`, 2026-12-29T09:42:28Z):**
  `/describe` crashte op schema-invalide modeloutput (`'dict' object has no
  attribute 'rstrip'` in `_prepare_pr_answer`), waarna `_run_describe`
  `record_command_failure()` zette en de hele actie faalde (business-tycoon #24,
  run 52229669114). Fix: `_join_list_value` stringifyt non-str items en een
  non-str `description` gaat door `str()`; parametrized tests in
  `tests/unittest/test_pr_description_output_core.py`; delta 13 in
  PR-PIET-PATCH.md. E2E op pr-piet-test #56 groen (describe-stap gedraaid).
- **Statuscomment bij dedupe-skip (pr-piet #35):** een door dedupe
  overgeslagen run (parallelle auto-review + `/review`) overschreef de
  statuscomment met zijn eigen verdict (formele review APPROVED, status
  "findings" op pr-agent #5). `submit_review.py --dedupe-skipped-file` schrijft
  de state van de bestaande review; de reusable workflow spiegelt die state in
  de statusstap en zet `tier1_clean`/`tier2_clean` op false bij een dedupe-skip
  (geen dubbele tier 2). Tests: test_submit_review_dedupe.py +
  test_review_lock.py; suite 343 passed, 102 subtests.

## 2027-01-01 — Tier-1 default terug naar gpt-6.1-sol (na Copilot-quota-reset)

- De Copilot-maandquota van account m0nk111 (`individual_max`) reset om
  2027-01-01T00:00:00Z. Proefcall via de gateway om 00:00:45Z op
  `github-copilot/openai/gpt-6.1-sol` en `gpt-6-astra` → HTTP 200
  (`premium_interactions` 19999/20000, volgende reset 2027-02-01). Om 23:31Z
  was het nog HTTP 402 ("Copilot upstream rejected the request",
  `premium_interactions` remaining -2497).
- Operator-besluit 2026-12-31: zodra de quota open is, de tier-1 default terug
  op gpt-6.1-sol. In `reusable-pr-piet.yml`: `model_tier1` →
  `openai/github-copilot/openai/gpt-6.1-sol`, `model_tier1_label` →
  `gpt-6.1-sol`; per-model effort blijft (gpt-6.1-sol = medium, 1214 = max) en
  `temperature=1`/`override` volgen de route. README/AGENTS bijgewerkt;
  `tests/test_workflow_tier1_default.py` pint de defaults.
- Caller-check (2027-01-01): alle 64 caller-workflows (`.github/workflows/pr-piet.yml`)
  van de inventarisatie gelezen; 0 daarvan geven `model_tier1`/`model_tier1_label`
  mee (geen non-comment referentie) — de org-default is dus de enige bron.
- Aanleiding: deepseek-v4.1-flash-1214 (open-weights, max effort) faalde op
  grote PR's herhaaldelijk — oelala #406: 7 mislukte runs op één dag (~210
  runner-minuten), afwisselend `finish_reason: length` met lege content en
  niet-parseerbare YAML; bird-survival-godot #119 1× length-empty. Die PR's
  zijn alsnog gereviewd/merged; het falen kostte wel runner-tijd en
  handmatige retries.
