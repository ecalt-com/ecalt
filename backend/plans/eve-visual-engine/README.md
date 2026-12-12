# EVE (ECALT Visual Engine) — Gap Analysis and Plan

**Source:** `ECALT Visual Engine (EVE) — CTO Blueprint v1.0.pdf` (4 Dec 2026, sections 0–12 only; the PDF ends at 12.6, so the blueprint's Section 15 build order and Phase 0 definitions are missing).
**Compared against:** this repo as of 2026-12-06 (FastAPI + Supabase Postgres + Railway; Vite/React frontend on Vercel).
**Status (2026-12-06):** Phase 0 done ([phase-0-baseline.md](phase-0-baseline.md)). Phases 1–6 implemented on `feature/dev` behind default-off flags (Phase 4 backend only); migrations 027–031 written, not yet applied to dev or prod. Frontend work is documented, not built, unless told otherwise.

| Phase | Status |
|---|---|
| 0 Verify, measure, decide | Done |
| 1 Cost governor + provenance | Pushed (41ed9fd), flag off, migration 027 pending |
| 2 QA service | Pushed, flag `EVE_QA_ENABLED` off, migration 028 pending |
| 3 Track A routing upgrade | Pushed, flags `EVE_ROUTING_ENABLED` / `EVE_OWN_ASSET_SEARCH_ENABLED` off, migration 029 pending |
| 4 Template catalogue and motion | Backend implemented, flag `EVE_TEMPLATES_V2_ENABLED` off until the frontend renderers ship (no migration) |
| 5 Freshness layer and atoms | Pushed, flags `EVE_FRESHNESS_ENABLED` / `EVE_ATOMS_ENABLED` off, migration 030 pending |
| 6 Track B MVP | Pushed, flag `EVE_TRACK_B_ENABLED` off, dry-run by default, migration 031 pending |
| 7–8 | Not started |

---

## 1. Headline findings

1. **The blueprint targets a stack ECALT does not run.** It assumes TypeScript, Lambda, Step Functions, DynamoDB, S3, CloudFront and `ai.ts`/`db.ts`/`storage.ts`. ECALT is Python/FastAPI on Railway with Supabase Postgres and Supabase Storage. The blueprint's *architecture* maps cleanly; its *infrastructure* does not. Decision D1 below.
2. **Track A is about 60% already built** as the Visual Intelligence Layer (`visual_*` services, migrations 010–012, ten native renderers, Wikimedia retrieval, image gateway, telemetry). EVE Track A is mostly an extension of that, not a new build.
3. **Track B (Reach Content) does not exist at all.** There is no trend ingestion, no pack generation, no approval bot, no publisher. This is the bulk of new work.
4. **Several blueprint rules conflict with the repo or with existing decisions** (section 4).
5. **The blueprint is not self-consistent in places** (section 5) and has a lot of unverified `[VERIFY]` facts that must be checked before anything depends on them.

---

## 2. Concept mapping: blueprint to repo

| Blueprint component | Repo equivalent | Status |
|---|---|---|
| Brief Service (`VisualBrief`) | `visual_planner_service` (`VisualPlan`) | Partial. Plan has pattern, modality, `generationAllowed`; no `factual`, `aspect`, `textOverlay`, `freshnessEpoch`, `budgetCapUsd`, `sourceFacts`, `safety` |
| Visual Router, tiers T0–T5 | `visual_router_service` (NATIVE_RENDER, RETRIEVE, GENERATE_IMAGE, GENERATE_VIDEO) | Partial. Maps to T0, T1, T2, and a stub for T4. No T3 motion, no T5, no capability-fit scoring, no cost reservation, no escalation/retry ladder |
| Renderer fleet (Remotion, Fargate) | Frontend React renderers (10 patterns, client-side) | Different model. Today every visual is rendered in the browser from a JSON recipe. EVE wants server-rendered SVG/MP4 |
| Asset registry and ledger | `visual_learning_objects`, `visual_assets`, `visual_plans`, `visual_events` | Partial. License fields exist. Missing: prompt hash, model version, cost per asset, QA verdict, TTL, usage count |
| QA service (6 gates) | None. Only schema validation of recipes plus content_filter | **Gap** |
| Cost Governor | `provider_service.check_budget` / `record_image_usage` (per user) | Partial. No per-track/per-tier daily caps, no atomic reserve, no circuit breakers, no 50/80/100% alerts. (`ai_alert_service` covers credit exhaustion only) |
| Provider adapters by capability | `provider_service` (model config in `ai_provider_config`) | Partial. Text/image providers exist; no capability-typed registry, no free-tier admission filter, no region rule |
| Freshness layer | `cache_invalidations` (024), `knowledge_service` | **Gap.** No per-topic daily freshness doc, no `fact_deps` |
| Atoms (explanation tiers, analogies, misconceptions, question pool) | Step content, quizzes, review items | Partial overlap. Not keyed by `concept#level#lang#epoch` |
| Concept graph (about 300 nodes per topic) | `concept_key` on VLOs only | **Gap.** No curriculum graph |
| T0 template catalogue (11 templates) | 10 native patterns (process_flow, cycle, comparison, timeline, hierarchy, ...) | Partial. Missing: scale-compare, trajectory, plot, cutaway, number-line, equation-reveal, compare-slider, map-overlay, stick-explainer, music-notation. Existing patterns (process_flow, cause_effect, ...) are not in the blueprint list |
| Learner controls and rate limits | None | **Gap** |
| TTS, captions, subtitles | `language_service`; no TTS | **Gap** |
| Track B pipeline, scoring, packs, approval bot, publisher hub, A/B bandit, analytics loop | Notification pipeline and `copy_generator` (emails/WhatsApp to existing users only) | **Gap, entirely new** |
| Provenance endpoint `GET /provenance/{id}` | None | Gap (small) |
| Kill switches, gate levels G0–G4 | Feature flags in `config.py` (env-based, redeploy to change) | Partial. Need DB-backed switches reachable from the approver bot |

---

## 3. What is already done and should not be rebuilt

- Planner, registry, router, orchestrator, fallback chain, recipe schemas (10 patterns), versioned VLO reuse, telemetry, Wikimedia Commons retrieval with license gating, image generation gateway with `visual-assets` bucket, admin diagnostic endpoint.
- Live on prod since 2026-08-31 (native render, retrieval, telemetry). Image generation is verified end to end via the admin endpoint.
- Frontend renderers and `ImageRenderer`.

EVE Phase A work must extend these and keep the existing flags and behaviour intact.

---

## 4. Conflicts with existing repo rules or decisions

| # | Blueprint says | Repo reality | Proposed resolution |
|---|---|---|---|
| C1 | Stack: TS, Lambda, DynamoDB, S3, CloudFront | Python, Railway, Supabase | **D1: keep our stack.** Postgres tables, Supabase Storage, APScheduler/queue. Only the GPU/Remotion rendering needs a new runtime |
| C2 | "Feature code never imports a provider SDK; every model call through `ai.ts`" | `provider_service` is the existing choke point, but `image_service`/`visual_image_service` use `_get_openai` directly | Treat `provider_service` as the `ai.ts` equivalent; add a lint/test gate; route image/video through it |
| C3 | "40% AI-spend revenue cap enforced atomically in code" | Verified: only per-user `check_budget` exists; no company-wide cap in code | Build it in Phase 1 (section 6.1) |
| C4 | Free-tier image providers (Cloudflare FLUX, Hugging Face) are fine for Track A | Track A audience includes minors; Section 5.7 says only sanitised concept intent goes out. Free tiers may train on prompts | Admission filter must be code-enforced; keep OpenAI image path as the paid fallback; legal review of ToS |
| C5 | Default text model "GPT-6 Luna", price $0.10/$0.50 per M | Repo's configured models are `gpt-4.1-nano/mini`, plus schools pinned to `gpt-6` (see schools memory); pricing unverified | Use whatever `provider_service` is configured with; do not hardcode Luna |
| C6 | Retrieval from Wikimedia/NASA/Openverse for all learners | Wikimedia retrieval is deliberately gated off for `kids`/`teens` (no SafeSearch equivalent) | Keep the gate. NASA/ESA are curated and could be allowed for minors; Openverse not without moderation |
| C7 | Minors default to stricter safety profile | Matches family-profiles design; but a vision moderation gate does not exist | Build in QA service before enabling any generative path for minors |
| C8 | Track B "never targets minors"; adults only | Consistent with the consent work (parental accounts, profiles v2) | Add to QA checklist; keep kid-profile data out of packs entirely |
| C9 | Prod DB writes | Prod migrations are hand-applied (`run_migrations.py --file`); local dev uses dev Supabase | All EVE migrations follow that process; ask before touching prod |
| C10 | Local environment | Local dev shares prod notification infra and once double-sent emails | Track B publisher must be hard-disabled outside prod (`SCHEDULER_ENABLED`-style guard, per-platform kill switches default off) |

---

## 5. Problems and ambiguities inside the blueprint

1. **Section 15 is missing** (build order, phases, acceptance tests, "Phase 0" measurements). We must define these ourselves (section 7 below) or get the rest of the document.
2. **Two ladders disagree.** Router (4.3) says the lowest tier whose fit passes wins; the Track A ladder (5.4) says retrieve, T0, T1, T2, T3, T4. Retrieval from our own asset table is a separate step before the router. Unify into one documented order.
3. **Sora 2 shutdown (24 Sep 2026), Veo/Wan/Kling prices, LTX and Hunyuan licence thresholds, Cloudflare Neuron limits, GPT-6 Luna pricing, IndiaAI subsidy eligibility** are all `[VERIFY]` and none can be assumed.
4. **"Never bake text into pixels"** is right but conflicts with generative stills that include labels. QA must reject text artefacts; prompts must forbid text (blueprint says so; needs a test).
5. **WhatsApp Channel and TikTok publishing** may not have official automation; blueprint admits this. Plan assumes manual fallback.
6. **X, Instagram, YouTube** quotas and review requirements are listed with contradictory figures (YouTube 1,600 vs 100 units). Phase 0 must read the current docs.
7. **Human approval via Telegram** adds a new external dependency and a new secret surface. Need a decision on who the approver(s) are and a second approver for medium-sensitivity packs.
8. **Legal/ownership questions the PDF raises but does not answer:** founder-voice posts "checked against any employer outside-business policy"; EU AI Act labelling; AI-content labels per platform; DPDP implications of analytics.
9. **Cost sketches are `[ESTIMATE]`.** Nothing is measured. Phase 0 must measure real cost per learner and per pack before any caps are set.

---

## 6. Decisions (recorded 2026-12-06)

| ID | Decision | Outcome |
|---|---|---|
| D1 | Stack | **Keep Python/FastAPI/Supabase/Railway.** Remotion/ffmpeg render worker only if video is ever built |
| D2 | Scope order | **Track A first.** Track B starts after Phase 5 |
| D3 | Server vs client rendering | Client-side recipes for T0; server render only for video and Track B images (recommendation accepted by default) |
| D4 | Free-tier image providers | Never for learner traffic; Track B marketing assets only after ToS review (default) |
| D5 | Track B approval surface | **Admin page** (existing admin auth); Telegram quick-approve later |
| D6 | v1 platforms | **Telegram, LinkedIn, Facebook Page.** Others deferred |
| D7 | Budget and cap | **Best scenario proposed in section 6.1; needs your sign-off on the three numbers marked (you)** |
| D8 | Blueprint Sections 13-15 | **Not available.** Section 7 phases and acceptance tests replace them |

### 6.1 Budget scenario (proposal)

**Finding:** the "40% AI-spend revenue cap" is not enforced anywhere in the backend today. What exists is a per-user budget (`token_budget_cents`) per plan, e.g. Individual $10 price / $7.60 budget (76%), Student $5 / $3.60 (72%), Family $30 / $15.60 (52%), Free trial $0.20 flat. Those are per-user ceilings, not a company-wide revenue cap. So EVE needs its own cap and it should sit *on top of* the per-user checks, not replace them.

**Design: three nested limits, all enforced by the atomic reserve in the cost governor (Phase 1).**

1. **Per-learner (existing, unchanged).** `check_budget` / `record_image_usage`. Generated stills count against the learner's budget as they do for hero images today.
2. **EVE pool cap (you):** a monthly ceiling for all EVE-attributed spend, defined as a share of trailing-30-day revenue, with an absolute floor so it works while revenue is small.
   `eve_monthly_cap = max(FLOOR, SHARE x revenue_30d)`. Proposed: **SHARE = 5%**, **FLOOR = $50/month** (you to confirm both). Daily cap = monthly / 30, with a 2x burst allowance and a rolling carry-over of unused days.
3. **Track B fixed allowance (you):** its own cap, never above 30% of the EVE pool. Proposed **$15/month** to start (text generation for 1-3 packs a day costs cents; the figure is mostly headroom for T2 stills).
4. **Global company cap:** keep the blueprint's 40% rule as an alarm-and-throttle on *total* AI spend / revenue_30d across everything (chat, journeys, schools, EVE), because that is the number the business actually cares about. Phase 0 defines how revenue is read (Stripe and Razorpay, INR converted) and Phase 1 enforces it. Until revenue data is wired, use the floor only.

**Per-tier daily caps inside the EVE pool (starting values, tune after Phase 0 measurement):**

| Tier | Share of daily EVE cap | Why |
|---|---|---|
| T0 code, T1 stock | uncapped (near-zero cost) | The default path |
| T2 generated still | 60% | Main variable cost; images are about 0.9 to 4.2 cents each at current config |
| T3 motion | uncapped (compute only) | Client-side |
| T4/T5 video | 0% until Phase 8 | Not built |
| Track B | separate fixed allowance above | Isolated so marketing can never starve learners |

**Degradation order at 80/100% of any cap:** stop T2 first, then new atom generation, then planner plus recipe calls for uncached steps. T0 renders of already-planned recipes and all cached assets keep working. At 100% the system serves text only and alerts the admin through the existing Brevo path.

**Why this is the best fit now:** it protects learners (per-user budgets untouched), isolates growth content, scales with revenue instead of a guessed constant, and every number lives in a DB config row so it can change without a deploy.

**To sign off (you):** SHARE (5%), FLOOR ($50), Track B allowance ($15/month). Phase 0 will replace guesses with measured spend before any of them go live.

---

## 7. Phased plan

Each phase has acceptance tests. Do not start a phase before the previous gate passes. Every feature gets a Playwright E2E on dev (standing rule), tested in dark mode.

### Phase 0 — Verify, measure, decide (no product code)
- Resolve D1–D8.
- Create `docs/eve/verification-log.md`; check every `[VERIFY]` item against the provider's own docs and log the date. Priority: OpenAI image pricing, the configured text model prices, Cloudflare Workers AI free limits and ToS (training on prompts), Wikimedia/NASA licence terms, platform posting APIs (LinkedIn, Facebook, Telegram first).
- Measure from prod data: visuals per step, share of steps by strategy (`visual_plans`), cost per generated image, cache hit rate (`visual_events`), current monthly AI spend vs revenue.
- Define the revenue source for the global cap (C3, section 6.1) and confirm the three budget numbers.
- Spike: Remotion rendering of one T0 template to SVG/MP4 in a container; time and cost.
- **Gate:** decisions recorded, verification log has the first batch, a measured baseline exists.

### Phase 1 — Cost Governor + provenance (Track A foundation, low risk)
- Migration 027: `eve_spend_ledger` (date, track, tier, amount, count) with an atomic reserve (`INSERT ... ON CONFLICT DO UPDATE ... WHERE spent + x <= cap`), `eve_kill_switches`, and extra columns on `visual_assets` (`prompt_hash`, `model_version`, `cost_usd`, `qa_verdict`, `expires_at`, `ai_generated`).
- `eve_cost_governor_service`: `reserve()`, `commit()`, per-track and per-tier caps, circuit breaker per provider (error rate over 5 minutes), alerts at 50/80/100% through the existing Brevo admin alert path (`ai_alert_service`).
- Route existing image generation through it (no behaviour change when caps are not hit).
- `GET /api/v1/admin/provenance/{asset_id}`.
- Lint/unit test that feature modules do not import provider SDKs directly (C2).
- **Acceptance:** concurrent-reserve test cannot overspend; breaker trips and recovers; existing visual tests stay green (546+); 100% cap degrades to T0 only.

**Phase 1 as built (2026-12-06):**
- `../migrations/027_eve_cost_governor.sql`: `eve_budget_config` (seeded with the section 6.1 numbers), `eve_spend_ledger`, `eve_kill_switches`, `eve_alerts_sent`, provenance columns on `visual_assets`.
- `app/services/eve_cost_governor_service.py`: caps (pool, track, day with burst and month remainder, T2 share), atomic `reserve`/`settle`/`release` (track-day `*` row locked `FOR UPDATE`), `record_spend` for text calls, `track_open` pre-check, kill switches, per-process circuit breaker (over 20% errors in 5 min with at least 5 calls, 5 min cooldown), 50/80/100% admin emails once per day, global spend check.
- Spending fails closed on DB errors; the planning pre-check fails open.
- Wiring: T2 images reserve before the call and settle at the actual price; planner and recipe tokens are recorded as tier `brief` (F4); planning is skipped when Track A is closed.
- `provider_service.generate_image()` and `moderate()` are now the only image and moderation entry points (F6), enforced by `tests/unit/test_provider_boundary.py`. Per-quality image costs (F5).
- `create_active_vlo_with_asset()` writes VLO and asset in one transaction (F2); assets carry provenance. `apikey` header on visual uploads (F3).
- Scheduler job `eve_global_spend_check` every 6 h (prod only): trips `tier:T2` with reason `global_ai_cap` over the alarm and lifts only that switch when back under.
- Admin API: `GET /api/v1/admin/eve/budget`, `PUT /admin/eve/config/{key}`, `PUT /admin/eve/kill-switches/{scope}`, `GET /admin/eve/provenance/{asset_id}`. The admin UI for these is not built; see `frontend-changes.md`.
- Tests: `tests/unit/test_eve_cost_governor.py`, `test_eve_phase1_wiring.py`, `test_provider_boundary.py`, and `tests/integration/eve/test_eve_governor_db.py` (real Postgres: 30 concurrent reservations against a 10-cent cap grant exactly 10).
- **Deploy order:** apply 027 before deploying this code. Retrieval and image-generation asset writes include the new columns, so they fail on a database without 027 (only matters where `VISUAL_RETRIEVAL_ENABLED` or `VISUAL_IMAGE_GENERATION_ENABLED` is on).
- **To turn on:** apply 027, set `EVE_COST_GOVERNOR_ENABLED=true`, check `GET /admin/eve/budget`.

### Phase 2 — QA service (gates before any wider generation)
- `eve_qa_service`: technical gate, safety gate (moderation on text and image; stricter for minors), vision match (existing multimodal model scores brief-to-asset), fact check for factual briefs against sources, brand/legal gate, review states (`auto_approved`, `needs_review`, `approved`, `rejected`) with reviewer id.
- Admin review queue endpoint (frontend documented, not built).
- Wire QA into the orchestrator so generated and retrieved assets are not served until verdict is `auto_approved`/`approved`.
- **Acceptance:** adversarial test set (text artefacts, real-person likeness, wrong labels) blocked; factual-doubt content falls back to T0; weekly 1–2% sampling job exists.

**Phase 2 as built (2026-12-06):**
- `../migrations/028_eve_qa.sql`: `qa_verdict`, `qa_checked_at`, `qa_sampled_at`, `qa_reviewed_at`, `qa_reviewer` on `visual_learning_objects`; `visual_qa_events` (every gate result, human decision, learner report, sample); QA knobs in `eve_budget_config` (`qa_vision_min_score` 0.7, `qa_minor_category_score` 0.2, `qa_sample_pct` 2).
- `app/services/eve_qa_service.py`: gates in order technical → brand/legal → safety → vision match (images) or fact check (native recipes). Hard fail → `rejected`; soft fail or a gate that could not run → `needs_review`; else `auto_approved`. Paid gates are skipped after a hard fail. Minor profile (bands `kids`, `teens`, `all`) rejects at any unsafe moderation score ≥ 0.2. A real-person likeness is rejected for generated images and minor audiences, and sent to review for retrieved photos in adult lessons.
- `provider_service.complete_vision()` and interaction type `visual_qa` (`gpt-6-luna`); QA spend is recorded as EVE tier `qa`.
- Orchestrator: QA runs before a VLO is saved and the verdict is written at birth. Native recipes get one fresh retry on a failed review. `rejected` is saved blocked and the chain moves to the next strategy; `needs_review` stops the chain and the plan is `queued`.
- Serving: `GET .../steps/{id}/visual` returns `unavailable` for a blocked VLO, and (QA on) for `needs_review`/`rejected`. VLOs from before QA (verdict NULL) are served as before.
- Learner report: `POST /api/v1/journeys/{id}/steps/{id}/visual/report` (`vloId`, `reason` wrong|confusing|inappropriate|broken|other, `note`), 10/hour. Takes the visual down at once (`needs_review`).
- Admin: `GET /api/v1/admin/eve/qa/queue?status=needs_review|sample|rejected`, `POST /admin/eve/qa/{vlo_id}/decision` (`approved`|`rejected`, `reason`), `GET /admin/eve/qa/stats` (verdict counts, reports, agreement of confident auto verdicts with humans, for the 12.6 promotion rule).
- Scheduler `eve_qa_sampling` (Mon 05:15, prod only): samples `qa_sample_pct`% of last week's auto-approved VLOs for human review; they stay served.
- QA columns are only read or written while `EVE_QA_ENABLED` is on, so the code runs on a database without 028 while the flag is off.
- Tests: `tests/unit/test_eve_qa.py` (gates and the adversarial set), `test_eve_qa_wiring.py` (chain, serving gate, report, admin), `tests/integration/eve/test_eve_qa_db.py` (real Postgres). Live check `scripts/eval_eve_qa.py` against the real models: **7/7** on 2026-12-06 (supported recipe approved; wrong number held; unsafe label rejected; matching photo approved; mismatched photo held at alignment 0.02; real person rejected for a mixed audience and held for adults).
- **To turn on:** apply 027 and 028, set `EVE_QA_ENABLED=true`. Expect some diagrams in review at first; watch `GET /admin/eve/qa/stats`.

### Phase 3 — Track A routing upgrade
- Extend `VisualPlan` into `VisualBrief` (fields from the blueprint that are missing) via a versioned prompt bump.
- Router: capability-fit scoring, `factual` brief means T0/T1 only, escalation ladder with one revised-prompt retry, cost reservation before dispatch.
- Own-asset retrieval (embedding search over `visual_assets`) before spending anything; needs pgvector (check availability on Supabase and in dev).
- Learner-initiated generation controls and rate limits (free vs paid), thundering-herd lock, dedup by `briefId`.
- Region rule: never route EEA/CH/UK learners to free-tier Gemini; enforce in the adapter filter (C4).
- **Acceptance:** share of requests served at T0/T1 measured and reported; no learner-text reaches a provider (test with canary strings).

**Phase 3 as built (2026-12-06):**
- **Brief** (`VisualPlan`, alias `VisualBrief`, planner prompt v5): the planner now sets `factual`, `aspect`, `textOverlay`, `sourceFacts`; code sets `safety` (minor/general from the grade band), `freshnessEpoch` and `briefId` (hash of everything that decides the picture) in `finalize_brief()`. `factual` defaults to true, and generation needs `factual=false`. `budgetCapUsd` is not a brief field: the governor's reservation is the cap.
- **Router** (`visual_router_service.py`): every enabled strategy gets a capability fit (0–1); those below `router_min_fit` (0.5) are dropped; the rest form a ladder, cheapest tier first. ~~Factual briefs get no T2/T4.~~ **Changed 2026-12-12 (owner decision):** the planner marked almost every lesson factual, so no lesson ever got an AI picture. A T2 picture is now allowed whenever the planner allows generation and the visual needs no words or labels (`textOverlay` false), factual or not: generated pictures are text-free (`visual_image_service`) and pass the vision QA gate. Labelled visuals stay T0. When the planner asks for `generated_image` the photo search is skipped. Planner prompt v7/v8. An appearance brief (real-world look, image modality) scores a diagram 0.3, so it goes to a photo. `select_strategy` keeps its old contract.
- **One order** (resolves README "two ladders disagree"): exact VLO reuse → (before the first paid tier) own-asset search → same-brief reuse → in-flight claim → the ladder.
- **Own-asset search**: brief embeddings (`text-embedding-3-small`, 512 dims, via `provider_service.embed`) on image VLOs, pgvector HNSW. Measured: embeddings rate a red vs a white blood cell 0.82, above true paraphrases (0.65–0.85), so similarity (≥ `own_asset_min_similarity`, 0.6) only picks up to 3 candidates and each must pass the QA vision check against the new brief before reuse. Adults-only images never go to young audiences; blocked/unreviewed never.
- **Dedup and thundering herd**: VLOs carry `brief_id`; a servable VLO with the same brief is reused; otherwise `eve_brief_claims` gives one producer per brief (3-minute claim, released in `finally`); others wait up to 30 s for its result, then go text-only rather than pay twice.
- **Escalation**: T0 recipes retry once (Phase 2); T2 retries once with a revised prompt built from the QA findings (e.g. "no text, letters or numbers"); the better verdict wins; then the next tier.
- **Learner T2 allowance**: per paying account (`billing_uid`) per day, `learner_t2_daily_free` 0, `learner_t2_daily_paid` 5; one per request whatever the retries; fails closed.
- **Outbound sanitising** (blueprint 5.7): retrieval queries, image prompts and embeddings get only the brief, with emails, links, phone numbers and @handles stripped, max 400 chars. Canary test: learner text, an email and the uid never reach any of them.
- **Region rule (C4)**: `provider_allowed()`: free-tier providers (Gemini free, Cloudflare FLUX, Hugging Face) never for EEA/CH/UK, an unknown region, or an audience that may include minors; unknown providers never. Enforced in `visual_image_service`. Background planning has no region, so free tiers are effectively off until a region is passed (`plan_visual_for_step(region=...)`).
- **Report**: `GET /api/v1/admin/eve/routing/stats?days=30` → plans by strategy, served by tier, `t0_t1_share_pct`.
- Migration `029_eve_routing.sql`: `brief_id`, `eve_brief_claims`, `eve_learner_quota`, four knobs, and (where pgvector exists) `brief_embedding vector(512)` + HNSW index. Test Postgres (local compose and CI) is now `pgvector/pgvector:pg15`. Prod Supabase has pgvector 0.8.0 available, not installed; 029 installs it into `extensions`.
- Tests: `tests/unit/test_eve_routing.py`, `tests/integration/eve/test_eve_routing_db.py` (12 concurrent claims → exactly one). Live check `scripts/eval_eve_routing.py`: **6/6** on 2026-12-06 (photosynthesis factual → diagram; aurora factual → photo; story mood → not factual; red cells photo reused for a red-cell brief; white-cell photo refused; aurora photo reused for a paraphrase).
- **To turn on:** apply 029; `EVE_ROUTING_ENABLED=true`; then `EVE_OWN_ASSET_SEARCH_ENABLED=true` (needs pgvector; old image VLOs have no embedding, so reuse grows from new ones).

### Phase 4 — Template catalogue and motion
- Add the missing T0 templates in priority order by measured demand: `equation-reveal`, `plot`, `number-line`, `scale-compare`, `trajectory`, `cutaway`, then `map-overlay`, `compare-slider`. Skip `stick-explainer` and `music-notation` until the Remotion spike (Phase 0) and music platform exist.
- Text only as overlay data (already the model for native renderers).
- T3 motion (still plus pan/zoom) as a client-side CSS/canvas effect first, server video only if Phase 0 shows a need.
- Reduced-motion static variants and alt text for every visual (extend existing a11y work).
- **Acceptance:** every recipe schema has validation tests and a symbolic or data check for maths content; E2E on dev renders each template in dark mode.

**Phase 4 as built (2026-12-06), backend:**
- Seven new T0 templates with typed recipe schemas (`app/models/visual_recipe_schemas.py`): `equation_reveal`, `plot`, `number_line`, `scale_compare`, `trajectory`, `cutaway`, `map_overlay`. `compare_slider` deferred: it needs two matched images, so it belongs with retrieval (T1), not a code-drawn recipe. `stick_explainer` and `music_notation` skipped as planned.
- **Maths and data checks** in the schemas, so a wrong recipe never becomes a VLO:
  - `equation_reveal`: each step must be equivalent to the one before (same solution set; for expressions, same value). A dropped root (`x^2 = 9` → `x = 3`) is caught.
  - `plot`: functions use only x and are defined over most of the range; annotations claiming a point on a curve must be on it; points inside the range.
  - `number_line`: an `inequality` must match the shading exactly, open/closed ends included.
  - `scale_compare`: over 1000× spread needs a log scale.
  - `trajectory`: any range, peak height or flight time the lesson states must match projectile physics within 2%.
  - `cutaway`: unique layers; drawn to scale only when every layer has a thickness (`to_scale`).
  - `map_overlay`: ISO country codes; markers inside the bounds (date-line crossing handled).
- `app/services/visual_math.py`: a recursive-descent maths parser and float evaluator (no `eval`, no third-party parser). Equivalence is checked numerically at sample points and by root-finding along solution sets. sympy was the first choice; installing a new dependency was blocked in this session, and this also avoids running sympy's `parse_expr` (which uses `eval`) on model output.
- Recipe prompts: schema hints and per-template rules (ASCII maths grammar, "intervals must shade exactly the inequality", "only numbers the lesson states"). A rejected recipe's retry now includes the validation error ("step 3 does not follow from step 2").
- Planner prompt v6 (v5 plus the new patterns with one-line guidance) and router fit for them only while `EVE_TEMPLATES_V2_ENABLED` is on, because the frontend renders nothing for an unknown pattern.
- **Alt text for every visual** (`visual_presentation_service.alt_text`), built from the recipe's own data with no model call (e.g. "Solve. Worked steps: 2x + 3 = 7 becomes 2x = 4 becomes x = 2."); images use their brief plus attribution. Max 300 chars.
- **T3 motion** as a client-side hint (`motion`): `pan_zoom` on hook/anchor/demonstrate stills, `reveal` for sequence-like diagrams, `trace` for trajectories, otherwise `none`; always `reduced: "static"`. No server video (Phase 0 found no need).
- `GET .../steps/{id}/visual` adds `alt_text` and `motion`.
- Tests: `tests/unit/test_eve_templates.py` (100: parser safety, equivalence, every template's valid case and the errors it must catch, gating, alt text for all 17 patterns, motion). Live check `scripts/eval_eve_templates.py`: **8/8** lessons produced a valid recipe on 2026-12-06 (7 first try; the cutaway passed on the retry after seeing its error).
- **Left for acceptance:** the frontend renderers (`frontend-changes.md` Phase 4), then a Playwright E2E on dev rendering each template in dark mode, then turn on `EVE_TEMPLATES_V2_ENABLED`.

### Phase 5 — Freshness layer and atoms
- `freshness_docs`, `topic_sources`, `fact_deps` tables; nightly `freshness-refresh` job (prod-only scheduler guard, matches existing scheduler rules).
- Use `fact_deps` to invalidate only affected VLOs (builds on `cache_invalidations`).
- Atoms (analogies, misconceptions, question pool) only for a pilot topic first; measure cost against the blueprint's estimate before generalising.
- **Acceptance:** unchanged sources write nothing; a changed fact invalidates only dependants; cost per topic per day reported.

**Phase 5 as built (2026-12-06):**
- `../migrations/030_eve_freshness.sql`: `eve_topics` (with `atoms_pilot`), `topic_sources` (wikipedia | rss, last content hash), `freshness_facts` (value + epoch per fact), `freshness_docs` (daily snapshot per topic), `fact_deps` (fact → VLO), `eve_freshness_runs` (cost and outcome per topic per day), `concept_atoms`; knobs `freshness_max_sources_per_run` (50), `atoms_est_cents_per_concept` (0.5).
- `app/services/eve_freshness_service.py`, nightly job `eve_freshness_refresh` (02:40, prod scheduler only):
  - Reads each source (Wikipedia intro extract via the action API; RSS/Atom over https, no entity expansion, 1 MB cap) and hashes the normalised text. **Same hash: no model call and no write.**
  - Changed: `eve_freshness` model call (tier `freshness` on the EVE ledger) extracts facts. A fact is kept only if its value is in the source text (grounding) and is a bare value (≤ 40 chars, ≤ 6 words).
  - **A fact counts as changed only when its old value is gone from the source** (and it came from that source). The live check showed the model copies values with a different span on every run ("8,848.86 m" vs "8,848.86 m (29,031 ft)"); without this rule every edit to a page would take down unrelated visuals.
  - A changed fact gets epoch + 1; only VLOs in `fact_deps` for it are set `deprecated` and their plans detached, then those steps are re-planned with an "up-to-date facts" note (old → new) appended to the lesson text. A closed Track A budget or a failed extraction keeps the old hash, so the source is retried next night.
  - `fact_deps` are written when a visual is planned (`link_vlo`, orchestrator): a fact is linked when the recipe, description or source facts contain its value (numbers compared as numbers) **and** one of its terms, so a stray "8848" in an unrelated chart is not a dependant.
  - Not covered: the lesson text itself is not regenerated when a fact changes (only its visual). Step content regeneration is a content-pipeline decision and is left out.
- `app/services/eve_atoms_service.py`: analogies (1–3), misconceptions with corrections (1–5), multiple-choice question pool (3–8, one right answer), keyed `concept#level#lang#epoch` where epoch = 1 + number of fact changes in the topic, so a changed fact gives new atoms. Pilot topics only (`atoms_pilot`), current facts as grounding, one retry with the validation error, QA safety gate with the minor profile before saving. Measured cost per concept is reported against `atoms_est_cents_per_concept`.
- Admin API (UI documented in `frontend-changes.md`): `GET /admin/eve/freshness/topics`, `PUT /freshness/topics/{key}`, `POST /freshness/topics/{key}/sources`, `GET /freshness/topics/{key}/facts`, `POST /freshness/refresh[?topic_key=]`, `GET /freshness/report?days=` (per topic per day + atoms cost vs estimate), `POST /atoms`, `GET /atoms?topic_key=`.
- Tests: `tests/unit/test_eve_freshness.py` (matching, grounding, RSS safety, unchanged → no writes, change rules, atoms validation/caching/safety, admin, scheduler), `tests/integration/eve/test_eve_freshness_db.py` (real Postgres: unchanged source writes nothing, including formatting-only differences; a changed Everest height deprecates only the Everest-height visual and re-plans only its step, K2 and first-ascent visuals and an unrelated chart with the same number stay; atoms key moves to epoch 2 after the change; cost per topic per day). Live check `scripts/eval_eve_freshness.py`: **3/3** on 2026-12-06 (Everest, Jupiter, Human heart from live Wikipedia: every value grounded, 88–100% of keys reused on a second run, a simulated change to one number detected as exactly that fact). About 0.11 cents per extraction.
- **To turn on:** apply 030; `EVE_FRESHNESS_ENABLED=true`; create a topic and sources through the admin API; for atoms set `atoms_pilot` on one topic and `EVE_ATOMS_ENABLED=true`, generate for a handful of concepts, compare `GET /freshness/report` atoms cost with the estimate before adding topics.

### Phase 6 — Track B MVP (human-approved, minimal platforms)
- Migration: `trend_items`, `content_packs`, `pack_approvals`, `platform_specs`, `publish_receipts`.
- Source adapters with per-source rate limits (Wikipedia top-viewed, NASA/ESA RSS, YouTube trending via the Data API, exam calendar config). No scraping; Reddit/X only after terms review.
- Pipeline job (cluster, deterministic scoring from the rubric, safety filter, curriculum link with UTM deep links, selection with diversity rules, `TrendBrief` generation).
- Pack generation (script, visual briefs through the same router and QA, platform adaptation, preview bundle).
- Approval: admin page first (D5), then Telegram quick-approve. Expiry with no silent publish; two-person rule for medium sensitivity.
- Publisher Hub interface with Telegram first; LinkedIn and Facebook after app approval. Idempotency per `pack+platform+variant`, partial success, DLQ, per-platform kill switch, default off in non-prod.
- **Acceptance:** dry-run mode produces packs and approvals with nothing posted; all hard-drop topics blocked in tests; publisher cannot run when `ENV != prod`.

**Phase 6 as built (2026-12-06):**
- `../migrations/031_eve_track_b.sql`: `trend_items`, `platform_specs` (Telegram 1024 caption, LinkedIn 3000, Facebook 2000), `content_packs`, `pack_approvals`, `publish_receipts` (unique pack+platform+variant); knobs `track_b_packs_per_day` 2, `track_b_pack_ttl_hours` 36, `track_b_min_score` 40, `track_b_topic_cooldown_days` 7, `track_b_max_attempts` 3.
- `app/services/eve_trend_sources.py`: Wikipedia top-viewed (pageviews API, evergreen pages skipped), NASA and ESA RSS, YouTube mostPopular Education (only with `YOUTUBE_API_KEY`), admin-entered exam calendar. Minimum interval per source; no scraping.
- `app/services/eve_track_b_service.py`: deterministic hard-drop list (politics, religion, tragedy, crime, adult, drugs, gossip, minors, gambling) on the trend and again on the generated brief; medium-sensitivity list → two approvers. Token-Jaccard clustering; rubric score 0–100 (popularity 35, authority 15, curriculum fit 30, recency 10, corroboration 10); link to a published, public, non-kids marketplace journey, else `/explore?q=`; UTM deep links per platform. Selection: score ≥ minimum, cluster cooldown, one per category per day. TrendBrief (audience forced to adults; every number in a key fact must be in the source text, one retry), platform variants within limits (link, hashtags and AI label added in code; a link inside the text is refused), QA safety gate on all text, optional licensed Commons image through retrieval + safety + vision gates (adult profile, spend on track B). Track B budget checked before each pack.
- Approval (D5): admin endpoints; any rejection rejects; medium needs two distinct approvers; expired packs are never published.
- `app/services/eve_publisher_service.py`: Telegram (Bot API, photo caption or message), LinkedIn (Posts API, article link), Facebook (Page photos or feed). `guard`: posts only with ENVIRONMENT=production, Track B on, dry-run off, platform in `EVE_TRACK_B_PLATFORMS`, no kill switch (`eve`, `track:B`, `publisher:<platform>`, fail closed) and credentials set; otherwise the receipt says `dry_run` or `skipped` and nothing leaves. Idempotent receipts, partial success, retry on 429/5xx, dead-letter after 3 attempts.
- Scheduler (prod only): `eve_track_b_pipeline` 06:30, `eve_track_b_publish` every 15 min (also expires packs).
- Admin API (UI in `frontend-changes.md`): `GET /admin/eve/track-b/trends`, `POST /track-b/calendar`, `POST /track-b/run`, `GET /track-b/packs`, `POST /track-b/packs/{id}/decision`, `POST /track-b/packs/{id}/publish`, `GET /track-b/publisher` (what each platform would do and why), `GET|PUT /track-b/platform-specs/{platform}`.
- Tests: `tests/unit/test_eve_track_b.py` (61: every hard-drop category, scoring, selection, grounding, variants, sources, guard in every non-prod environment, kill switches), `tests/integration/eve/test_eve_track_b_db.py` (real Postgres: dry-run end to end makes one pack from two Artemis items, drops election/deaths/murder, approval, every receipt `dry_run` with no adapter called; two-person rule; rejection and expiry; in production telegram posted once only across three runs, facebook dead-lettered after 3 failures, pack `partial`; kill switch).
- **Not done:** no live run against the trend sources and models yet; LinkedIn and Facebook need app review and tokens; Telegram quick-approve deferred (D5). **To turn on:** apply 031, `EVE_TRACK_B_ENABLED=true` (dry-run stays on), review packs in the admin API for a week before setting `EVE_TRACK_B_DRY_RUN=false` and `EVE_TRACK_B_PLATFORMS=telegram` in production.

### Phase 7 — Learning loops and gate promotion
- Analytics tables (platform insights, UTM web events, cost per sign-up), weekly report to the approver.
- Hook/format bandit and weight re-fit after 30 days of data.
- Gate levels G0 to G3 with the blueprint's promotion and demotion criteria encoded and audited.
- Audit endpoint for every published item.

### Phase 8 — Video (only if demand is proven)
- Same rule the existing plan set for Phase 7: build only after telemetry shows real demand for motion.
- Decide self-host versus API from the 20-clip measurement in the blueprint. Verified provider and licence first.

---

## 8. Risks

| Risk | Mitigation |
|---|---|
| Wrong science shown to a child (blueprint's own worst failure) | Factual briefs are T0/T1 only; fact-check gate; report-a-problem control with 24h takedown |
| Public post off-brand or harmful | G0 for everything at launch; hard-drop list; two-person rule |
| Cost runaway | Governor with atomic caps, kill switches, default-off flags |
| Platform ToS or API access changes | Publisher adapters, unified-posting fallback, manual bundle fallback |
| Local dev firing real posts or emails | Prod-only publisher guard; verified earlier incident with notifications |
| Licences (FLUX dev vs schnell, LTX, Hunyuan) | Licence registry plus verification log before use |
| Scope creep from a 29-page spec | Hard phase gates; Track B starts dry-run only |

---

## 9. Immediate next steps

1. Confirm the three budget numbers in 6.1 (or say "go with the proposal").
2. Phase 0 starts: verification log, read-only prod baseline queries, revenue source for the global cap.
3. Phase 1 (cost governor) is the first code, behind a default-off flag.
