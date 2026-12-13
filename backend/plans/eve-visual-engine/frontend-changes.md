# EVE — frontend changes

**Status (2026-12-12): implemented.** Admin → **Visual Engine** tab (`pages/admin/tabs/eve/`: Budget & switches, Review queue, Routing, Diagram types, Freshness & atoms) and **Reach Content** tab (`ReachTab.tsx`), API wrappers in `lib/eveApi.ts`. Learner side in `components/visual/`: the seven Phase 4 renderers, alt text, motion (`motion.ts`), "Report a problem" (`ReportVisual.tsx`). E2E: `frontend/e2e/eve-frontend.public.spec.ts`. The sections below remain the contract.

Backend work for EVE lands first; these are the admin-panel screens it needs. Test in dark mode.

## Phase 1 — Budget and kill switches (admin panel, new "EVE" tab)

All endpoints are admin-only (`get_admin_user`).

### `GET /api/v1/admin/eve/budget`

```json
{
  "enabled": true,
  "day": "2026-12-06",
  "config": {"pool_share_pct": 5, "pool_floor_cents": 5000, "track_b_monthly_cents": 1500,
             "track_b_max_pool_pct": 30, "t2_share_pct": 60, "burst_multiplier": 2,
             "global_ai_alarm_pct": 40, "usd_inr_rate": 85},
  "monthly_revenue_cents": 3287.0,
  "monthly_caps_cents": {"pool": 5000, "A": 3500, "B": 1500},
  "tracks": {"A": {"month_spent_before_today_cents": 12.3, "daily_caps_cents": {"*": 225.8, "T2": 135.5}},
             "B": {"month_spent_before_today_cents": 0, "daily_caps_cents": {"*": 96.8, "T2": 58.1}}},
  "ledger_today": [{"track": "A", "tier": "*", "spent_cents": 1.6, "calls": 4},
                   {"track": "A", "tier": "T2", "spent_cents": 1.0, "calls": 2}],
  "kill_switches": [{"scope": "tier:T2", "tripped": false, "reason": null, "updated_by": "uid", "updated_at": "..."}],
  "breakers_open": [],
  "global": {"spend_cents": 7.5, "revenue_mtd_cents": 636.0, "ratio_pct": 1.2, "alarm_pct": 40, "breach": false}
}
```

Screen:
- Header: governor on/off (read-only; it's an env flag) and the global ratio against the alarm.
- Per track: today's spend against the daily cap as a bar with marks at 50/80/100%, plus month-to-date.
- Ledger table: tier, spend (cents), calls.
- Budget knobs: editable numbers → `PUT /api/v1/admin/eve/config/{key}` with `{"value": n}`. `*_pct` keys must be 0–100 (422 otherwise); unknown key → 404 `unknown_budget_key`.
- Kill switches: toggles for `eve`, `track:A`, `track:B`, `tier:T2`, `provider:openai`, with an optional reason → `PUT /api/v1/admin/eve/kill-switches/{scope}` with `{"tripped": bool, "reason": "..."}`. A bad scope → 422 `invalid_scope`. Show `reason = global_ai_cap` as "set automatically by the global spend check".

### `GET /api/v1/admin/eve/provenance/{asset_id}`

Returns licence, model, prompt hash, cost, QA verdict, the VLO and the plans that use it. 404 `asset_not_found`. Show it from wherever an asset is listed (e.g. a "Provenance" link).

## Phase 2 — QA review queue (admin) and "Report a problem" (learner)

### Admin: "EVE → Review" tab

- `GET /api/v1/admin/eve/qa/queue?status=needs_review|sample|rejected&limit=50` → `{"status", "items": [...]}`. Each item: `vlo_id`, `concept_key`, `grade_band`, `modality`, `renderer_type`, `recipe` (render it with the existing `VisualLearningObject` renderers), `asset_url`, `attribution`, `license_type`, `source_name`, `qa_verdict`, `used_by` (`[{journey_id, step_id}]`), `events` (newest first: `stage` auto|human|report|sample, `gate`, `passed`, `hard`, `score`, `verdict`, `detail`, `actor`, `created_at`).
- Show the visual, then the failed gates with their `detail` (`unsupported` items for fact checks, moderation `scores`, vision `flags` and `notes`), then any learner reports (`detail.reason`, `detail.note`).
- Approve / Reject buttons → `POST /api/v1/admin/eve/qa/{vlo_id}/decision` with `{"decision": "approved"|"rejected", "reason": "..."}`. 404 `vlo_not_found`.
- `sample` items are already live; approving just closes the spot check.
- `GET /api/v1/admin/eve/qa/stats?days=30` → `verdicts`, `human_decisions`, `agreement_pct` (null until humans have decided), `reports`. Show agreement against the 90% target.

### Learner: "Report a problem" on a visual

- Small text button under every visual (`StepNode` / `VisualLearningObject`).
- Choices: "This is wrong", "This is confusing", "This isn't appropriate", "It doesn't load", "Something else" (+ optional note, 500 chars) → `POST /api/v1/journeys/{journey_id}/steps/{step_id}/visual/report` with `{"vloId", "reason": "wrong"|"confusing"|"inappropriate"|"broken"|"other", "note"}`.
- 202 `{"status": "reported"}` → hide the visual straight away and say "Thanks, we've taken it down while we check it." 202 `{"status": "disabled"}` → just thank them. 404 `visual_not_found`, 429 when rate-limited.
- Child profiles: keep the button; the same flow applies.

### Serving

`GET .../visual` now returns `status: "unavailable"` for a visual awaiting review or rejected. No frontend change is needed: that status already renders nothing.

## Phase 3 — Routing report (admin)

- `GET /api/v1/admin/eve/routing/stats?days=30` → `{"days", "plans", "by_strategy": {...}, "served_by_tier": {"T0": n, "T1": n, "T2": n}, "served", "t0_t1_share_pct"}`. Show it on the EVE tab: a bar per tier and the T0/T1 share as the headline number (`null` = nothing served yet).
- New budget knobs appear in `GET /admin/eve/budget` `config` and use the same edit control: `router_min_fit` and `own_asset_min_similarity` (0–1, 422 above 1), `learner_t2_daily_free` and `learner_t2_daily_paid` (whole numbers).
- `strategy` on `GET .../steps/{id}/visual` may now be `OWN_ASSET` (one of our own images reused). Render it like `RETRIEVE_LICENSED_ASSET` / `GENERATE_IMAGE`: it has an `asset_url`.
- No learner UI changes.

## Phase 4 — New templates, alt text, motion (renderers)

Register each in `VisualLearningObject.tsx`'s `registry` by `renderer_type`, under `src/components/visual/renderers/`. Recipes are typed data; render text as text (no `dangerouslySetInnerHTML`). The backend has already validated the maths, so the renderer only draws. Backend flag `EVE_TEMPLATES_V2_ENABLED` stays off until these ship. Example recipes for each are `VALID` in `backend/tests/unit/test_eve_templates.py`.

| renderer_type | Recipe fields | Draw |
|---|---|---|
| `equation_reveal` | `title`, `steps[{expression, explanation}]` | One line per step, revealed in turn (Next button, or `motion.reveal`). `expression` is ASCII maths (`x^2`, `sqrt(x)`, `2x`): show it with KaTeX after a small ASCII→TeX conversion (`^` → superscript, `sqrt()` → √, `*` → ×), or as monospace text if KaTeX isn't loaded. Explanation in muted text beside it |
| `plot` | `xLabel`, `yLabel`, `xRange[2]`, `yRange[2]?`, `series[{id,label,kind,expression?,points?}]`, `annotations[{x,y,label,onSeries?}]` | SVG axes. `function` series: sample `expression` (y = f(x)) at ~200 points across `xRange` using a JS port of the same grammar (or mathjs `evaluate` with a whitelist), skipping non-finite values; `points`: dots. `yRange` null → fit to the data. Legend from `label`. Annotations as labelled dots |
| `number_line` | `min`, `max`, `tick`, `marks[{value,label?,style}]`, `intervals[{start,end,includeStart,includeEnd,label?}]`, `inequality?` | Horizontal line with ticks every `tick`. Intervals as a thick shaded bar; closed ends filled dots, open ends hollow; an interval reaching `min`/`max` gets an arrowhead (continues). Show `inequality` as the caption |
| `scale_compare` | `unit`, `items[{id,label,value}]`, `logScale` | Bars or circles sized by value; with `logScale`, a log axis and a visible "log scale" note. Values with the unit, e.g. "12,742,000 m" |
| `trajectory` | `initialSpeed`, `launchAngleDeg`, `launchHeight`, `gravity`, `claimed*` | Compute the path: x = v·cosθ·t, y = h + v·sinθ·t − g·t²/2 until y = 0. Draw the arc, mark the peak and landing point with their values; `motion.trace` animates a dot along it |
| `cutaway` | `subject`, `layers[{id,label,description?,thickness?}]` outermost first, `thicknessUnit?` | Concentric rings (or stacked bands). To scale only if every layer has `thickness`, otherwise equal widths with any known thickness in the label. Tap a layer → its description |
| `map_overlay` | `bounds[west,south,east,north]`, `highlightCountries[ISO2]`, `markers[{id,label,lat,lon}]` | Static world map (e.g. a bundled Natural Earth 110m TopoJSON with d3-geo, equirectangular, fitted to `bounds`; `west > east` means it crosses the date line). Fill highlighted countries; labelled pins for markers. No map tiles or third-party map requests |

### Alt text (all visuals)

`GET .../visual` now returns `alt_text` for every ready visual. Put it on the visual's root as `role="img"` + `aria-label={alt_text}` for SVG renderers, or as `alt` on `ImageRenderer`'s `<img>` (today it has none). Keep the existing visible captions.

### Motion (T3)

`motion` is `{kind: "pan_zoom"|"reveal"|"trace"|"none", duration_ms?, step_ms?, reduced: "static"}`.
- `pan_zoom` (stills): a slow CSS transform from scale 1.0 to 1.08 with a slight translate over `duration_ms`, once, no loop.
- `reveal`: show parts one by one every `step_ms` (existing `progressiveReveal` renderers already do this; use `step_ms` as the pace).
- `trace`: animate along the path once over `duration_ms`.
- Under `@media (prefers-reduced-motion: reduce)` (or `window.matchMedia`), always show the final, complete frame with no movement: that is what `reduced: "static"` means.

### Template preview (added with the frontend)

`POST /api/v1/admin/eve/templates/preview` `{pattern, recipe}` → `{pattern, recipe, alt_text, motion}` (admin only, nothing stored, works with `EVE_TEMPLATES_V2_ENABLED` off). 422 `invalid_recipe` with the failed check in `message` (e.g. "step 2 ('x = 5') does not follow from step 1"); 404 `unknown_pattern`. The admin "Diagram types" gallery draws each example through it.

Implementation notes: root element is `role="img"` with `aria-label`, except renderers with their own controls (`progressive_sequence`, `equation_reveal`, `trajectory`, `cutaway`), which use `role="figure"` so screen readers can still reach the buttons. Maths is shown as formatted text (superscripts, √, ×), not KaTeX, to avoid a new dependency. The map uses `world-atlas` 110m + `topojson-client` + `d3-geo`, lazy-loaded; alpha-2 → numeric ids in `components/visual/isoNumeric.ts`.

### E2E (acceptance)

Playwright on dev, dark mode: a test page or fixture journey that renders one recipe per new template (use the `VALID` recipes), with a screenshot of each, and checks `aria-label` equals `alt_text`. Then set `EVE_TEMPLATES_V2_ENABLED=true` on dev.

## Phase 5 — Freshness and atoms admin page

New tab in the admin EVE area (admin auth, existing admin API client). No learner-facing change: visuals whose facts changed simply re-plan, and the step's visual endpoint is unchanged.

| Section | API | Show |
|---|---|---|
| Topics | `GET /api/v1/admin/eve/freshness/topics` | Table: key, title, enabled, atoms pilot, facts count, dependants (visuals linked), sources with last change time |
| Add or edit topic | `PUT /admin/eve/freshness/topics/{topic_key}` `{title, enabled, atoms_pilot}` | Key: lower case letters, digits, `_ . -` (422 `invalid_topic_key` otherwise) |
| Add source | `POST /admin/eve/freshness/topics/{topic_key}/sources` `{kind: "wikipedia"\|"rss", ref}` | Wikipedia: page title (e.g. "Mount Everest"). RSS: https URL only (422 `invalid_source`). 404 `unknown_topic` if the topic doesn't exist |
| Facts | `GET /admin/eve/freshness/topics/{topic_key}/facts` | key, statement, value, terms, epoch (epoch > 1 means it has changed) |
| Run now | `POST /admin/eve/freshness/refresh?topic_key=` | Button. 409 `feature_off` while `EVE_FRESHNESS_ENABLED` is off. Show the summary: sources unchanged/changed/unreachable, visuals invalidated, cost, and each change (old → new) |
| Report | `GET /admin/eve/freshness/report?days=30` | Per topic per day: sources changed, facts changed/added, visuals invalidated, atoms generated, cost (cents). `atoms.topics[]`: sets, average cost vs `estimate_cents`, ratio (flag > 1.5 in amber) |
| Atoms | `POST /admin/eve/atoms` `{topic_key, concept_key, level, lang}`; `GET /admin/eve/atoms?topic_key=` | Generate form (pilot topics only; 409 `atoms_unavailable` with a message otherwise) and a list. Render the payload: analogies, misconceptions (belief → correction), questions with the right option marked |

E2E (dark mode, dev): create a topic with one Wikipedia source, run now, see facts listed and a report row; mark it pilot and generate atoms for one concept.

## Phase 6 — Track B approval page

Admin area, new "Reach content" tab.
- **Packs** (`GET /api/v1/admin/eve/track-b/packs?status=pending_approval`): card per pack with trend title/source/score breakdown, brief (angle, hook, key facts with source links), each platform's `final` text as it will post, image with attribution, sensitivity badge ("needs 2 approvers"), expiry countdown, approvals so far, receipts (status, link, last error).
- **Decide** (`POST .../packs/{id}/decision` `{decision, platforms[], note}`): Approve with platform checkboxes, Reject with a note. 409 `decision_refused` messages: already decided, expired, rejected.
- **Publish now** (`POST .../packs/{id}/publish`) for approved packs; show the receipts returned.
- **Publisher status** (`GET .../track-b/publisher`): per platform, `post` or why not (shows "not production", "dry run", "credentials not configured").
- **Trends** (`GET .../track-b/trends`), **Calendar** form (`POST .../track-b/calendar` `{key, title, summary, date}`), **Run now** (`POST .../track-b/run`), **Platform specs** editor (`PUT .../track-b/platform-specs/{platform}`).
E2E (dark mode, dev): run now (dry run), approve a pack, publish, see `dry_run` receipts.

## Bug found while recording (7 December): a wide visual slides under the AI Tutor — FIXED 2026-12-12

- **Where:** the journey page on desktop and narrow screens. A `process_flow` visual whose step chips don't wrap (5+ chips) is wider than the lesson column.
- **Cause:** in `components/StepNode.tsx` the step card's column (`pb-8 flex-1`) is a flex item with no `min-w-0`, so it grew to the diagram's width instead of letting `VisualCard`'s `overflow-x-auto` scroll it. (The lesson column in `Journey.tsx` already had `min-w-0`; the earlier note blamed it wrongly.)
- **Fix:** `min-w-0` on that column. A long flow now scrolls sideways inside its own card at every width.

## G-01 — profiles created while card verification is off (13 December 2026)

No change is required. While `CARD_VERIFICATION_REQUIRED` is off, nothing changes for users. After launch, restricted profiles get the existing 403 `consent_pending`, and the profile picker shows `verification_required`. Optional polish:
- When a 403 `consent_pending` carries `detail.reason === "verification_required"`, say "A parent needs to verify this profile" instead of "waiting for parental approval", and link the parent to `/family`.
- `POST /family/children` now also returns `verification_waived` (true while the card step is skipped).
- `GET /family/children/{uid}/consent` → `verification` now also has `verified_method`, `verifier`, `verification_waived_at`, `restricted_at`.
