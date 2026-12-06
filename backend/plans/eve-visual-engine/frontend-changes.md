# EVE — frontend changes (documented, not implemented)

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
