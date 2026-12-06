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
