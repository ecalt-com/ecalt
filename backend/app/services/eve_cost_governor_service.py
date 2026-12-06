"""EVE (ECALT Visual Engine) Phase 1 — cost governor.

Plan: backend/plans/eve-visual-engine/README.md, section 6.1 and Phase 1.

Three nested limits sit on top of the existing per-learner budgets
(subscription_service.check_budget, unchanged):

1. EVE monthly pool = max(pool_floor_cents, pool_share_pct x monthly revenue).
2. Track B gets a fixed allowance (never more than track_b_max_pool_pct of the
   pool); Track A gets the rest.
3. Per day a track may spend min(burst_multiplier x monthly/days, what is left
   of the month). Generated stills (tier T2) may use t2_share_pct of that.

Reservations are atomic: the track-day total row (tier '*') is locked with
SELECT ... FOR UPDATE, so concurrent requests cannot overspend.

Everything is a no-op while settings.EVE_COST_GOVERNOR_ENABLED is False:
reserve() hands back an ungoverned reservation and nothing touches the
database, so turning the code on changes nothing until the flag flips.

Database errors fail closed for spending (no reservation) and fail open for
reads that only gate planning, because planning costs fractions of a cent and
a broken ledger must not take every visual away.
"""
from __future__ import annotations

import calendar
import logging
import time
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timezone

from app.core.config import settings
from app.core.database import get_db

logger = logging.getLogger(__name__)

TRACKS = ("A", "B")
TOTAL = "*"
THRESHOLDS = (50, 80, 100)
GLOBAL_CAP_REASON = "global_ai_cap"

DEFAULT_BUDGET_CONFIG: dict[str, float] = {
    "pool_share_pct": 5.0,
    "pool_floor_cents": 5000.0,
    "track_b_monthly_cents": 1500.0,
    "track_b_max_pool_pct": 30.0,
    "t2_share_pct": 60.0,
    "burst_multiplier": 2.0,
    "global_ai_alarm_pct": 40.0,
    "usd_inr_rate": 85.0,
    # QA (Phase 2, migration 028)
    "qa_vision_min_score": 0.7,
    "qa_minor_category_score": 0.2,
    "qa_sample_pct": 2.0,
    "router_min_fit": 0.5,
    "own_asset_min_similarity": 0.6,
    "learner_t2_daily_free": 0.0,
    "learner_t2_daily_paid": 5.0,
    # Freshness and atoms (Phase 5, migration 030)
    "freshness_max_sources_per_run": 50.0,
    "atoms_est_cents_per_concept": 0.5,
    # Track B (Phase 6, migration 031)
    "track_b_packs_per_day": 2.0,
    "track_b_pack_ttl_hours": 36.0,
    "track_b_min_score": 40.0,
    "track_b_topic_cooldown_days": 7.0,
    "track_b_max_attempts": 3.0,
}

_CONFIG_TTL = 300.0
_SWITCH_TTL = 15.0
_config_cache: tuple[float, dict[str, float]] = (0.0, {})
_revenue_cache: tuple[float, float | None] = (0.0, None)
_switch_cache: tuple[float, dict[str, str]] = (0.0, {})


def enabled() -> bool:
    return bool(settings.EVE_COST_GOVERNOR_ENABLED)


def _today() -> date:
    return datetime.now(timezone.utc).date()


def clear_caches() -> None:
    """Test hook, and called after admin writes."""
    global _config_cache, _revenue_cache, _switch_cache
    _config_cache = (0.0, {})
    _revenue_cache = (0.0, None)
    _switch_cache = (0.0, {})


# ── Config ────────────────────────────────────────────────────────────────────

def get_budget_config() -> dict[str, float]:
    global _config_cache
    now = time.monotonic()
    if _config_cache[1] and now - _config_cache[0] < _CONFIG_TTL:
        return _config_cache[1]
    cfg = dict(DEFAULT_BUDGET_CONFIG)
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT key, value FROM eve_budget_config")
                for row in cur.fetchall():
                    cfg[row["key"]] = float(row["value"])
    except Exception:
        logger.warning("eve: budget config unreadable, using defaults", exc_info=True)
        return cfg
    _config_cache = (now, cfg)
    return cfg


def set_budget_config(key: str, value: float) -> None:
    if key not in DEFAULT_BUDGET_CONFIG:
        raise ValueError(f"unknown budget key: {key}")
    if value < 0:
        raise ValueError("value must be >= 0")
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO eve_budget_config (key, value) VALUES (%s, %s)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
                """,
                (key, value),
            )
    clear_caches()


# ── Revenue and caps ──────────────────────────────────────────────────────────

def monthly_revenue_cents(cfg: dict[str, float] | None = None) -> float:
    """Estimated monthly recurring revenue in US cents from active paid
    subscriptions (same definition of "paid" as family._paid_subscription).
    Razorpay plans are valued from base_price_inr_paise at usd_inr_rate."""
    global _revenue_cache
    now = time.monotonic()
    if _revenue_cache[1] is not None and now - _revenue_cache[0] < _CONFIG_TTL:
        return _revenue_cache[1]
    cfg = cfg or get_budget_config()
    rate = cfg["usd_inr_rate"] or DEFAULT_BUDGET_CONFIG["usd_inr_rate"]
    total = 0.0
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT s.payment_gateway, p.base_price_cents, p.base_price_inr_paise
                      FROM subscriptions s
                      JOIN plan_configs p ON p.plan_id = s.plan_id
                     WHERE s.status = 'active' AND s.plan_id <> 'free_trial'
                       AND (s.stripe_subscription_id IS NOT NULL
                            OR s.razorpay_subscription_id IS NOT NULL
                            OR s.razorpay_last_payment_id IS NOT NULL)
                    """
                )
                for row in cur.fetchall():
                    if row["payment_gateway"] == "razorpay" and row["base_price_inr_paise"]:
                        total += float(row["base_price_inr_paise"]) / rate  # paise / (INR per USD) = US cents
                    else:
                        total += float(row["base_price_cents"] or 0)
    except Exception:
        logger.warning("eve: revenue unreadable, treating as 0 (floor applies)", exc_info=True)
        return 0.0
    _revenue_cache = (now, total)
    return total


def monthly_caps(cfg: dict[str, float] | None = None, revenue_cents: float | None = None) -> dict[str, float]:
    cfg = cfg or get_budget_config()
    revenue = monthly_revenue_cents(cfg) if revenue_cents is None else revenue_cents
    pool = max(cfg["pool_floor_cents"], cfg["pool_share_pct"] / 100.0 * revenue)
    track_b = min(cfg["track_b_monthly_cents"], pool * cfg["track_b_max_pool_pct"] / 100.0)
    return {"pool": pool, "A": pool - track_b, "B": track_b}


def daily_caps(
    track: str,
    month_spent_before_today: float,
    today: date,
    cfg: dict[str, float] | None = None,
    revenue_cents: float | None = None,
) -> dict[str, float]:
    """Cap per tier for one track-day. Tiers not listed are limited only by the total."""
    cfg = cfg or get_budget_config()
    monthly = monthly_caps(cfg, revenue_cents)[track]
    days = calendar.monthrange(today.year, today.month)[1]
    average = monthly / days
    total = max(0.0, min(average * cfg["burst_multiplier"], monthly - month_spent_before_today))
    return {TOTAL: total, "T2": total * cfg["t2_share_pct"] / 100.0}


def _month_spent_before(cur, track: str, today: date) -> float:
    cur.execute(
        """
        SELECT COALESCE(SUM(spent_cents), 0) AS s FROM eve_spend_ledger
         WHERE track = %s AND tier = %s AND day >= %s AND day < %s
        """,
        (track, TOTAL, today.replace(day=1), today),
    )
    return float(cur.fetchone()["s"])


# ── Kill switches ─────────────────────────────────────────────────────────────

def _tripped_switches() -> dict[str, str]:
    """scope -> reason for every tripped switch. Raises on DB error."""
    global _switch_cache
    now = time.monotonic()
    if now - _switch_cache[0] < _SWITCH_TTL:
        return _switch_cache[1]
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT scope, reason FROM eve_kill_switches WHERE tripped = true")
            tripped = {r["scope"]: (r["reason"] or "") for r in cur.fetchall()}
    _switch_cache = (now, tripped)
    return tripped


def blocked_reason(track: str, tier: str | None = None, provider: str | None = None) -> str | None:
    """Name of the first tripped switch covering this call, or None."""
    scopes = ["eve", f"track:{track}"]
    if tier:
        scopes.append(f"tier:{tier}")
    if provider:
        scopes.append(f"provider:{provider}")
    tripped = _tripped_switches()
    for scope in scopes:
        if scope in tripped:
            return scope
    return None


def set_kill_switch(scope: str, tripped: bool, reason: str | None = None, updated_by: str | None = None) -> None:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO eve_kill_switches (scope, tripped, reason, updated_by)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (scope) DO UPDATE SET
                    tripped = EXCLUDED.tripped, reason = EXCLUDED.reason,
                    updated_by = EXCLUDED.updated_by, updated_at = now()
                """,
                (scope, tripped, reason, updated_by),
            )
    clear_caches()


def list_kill_switches() -> list[dict]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT scope, tripped, reason, updated_by, updated_at FROM eve_kill_switches ORDER BY scope")
            return [dict(r) for r in cur.fetchall()]


# ── Circuit breaker (per process) ─────────────────────────────────────────────
# Per worker on purpose: a provider failing for one worker fails for all, so
# each trips within a handful of calls. No shared state to keep consistent.

BREAKER_WINDOW_SECONDS = 300.0
BREAKER_MIN_CALLS = 5
BREAKER_ERROR_RATE = 0.2
BREAKER_COOLDOWN_SECONDS = 300.0
_provider_calls: dict[str, deque] = {}
_provider_open_until: dict[str, float] = {}


def record_provider_result(provider: str, ok: bool) -> None:
    now = time.monotonic()
    calls = _provider_calls.setdefault(provider, deque())
    calls.append((now, ok))
    while calls and now - calls[0][0] > BREAKER_WINDOW_SECONDS:
        calls.popleft()
    errors = sum(1 for _, good in calls if not good)
    total = len(calls)
    if total >= BREAKER_MIN_CALLS and errors / total > BREAKER_ERROR_RATE:
        _provider_open_until[provider] = now + BREAKER_COOLDOWN_SECONDS
        calls.clear()
        logger.warning("eve: circuit breaker open for provider=%s (%d/%d errors)", provider, errors, total)


def provider_available(provider: str) -> bool:
    return time.monotonic() >= _provider_open_until.get(provider, 0.0)


def reset_breakers() -> None:
    _provider_calls.clear()
    _provider_open_until.clear()


# ── Reservations ──────────────────────────────────────────────────────────────

@dataclass
class Reservation:
    track: str
    tier: str
    est_cents: float
    day: date
    governed: bool = True


@dataclass
class Crossing:
    scope: str
    threshold: int
    spent_cents: float
    cap_cents: float


def _ensure_rows(cur, today: date, track: str, tier: str) -> None:
    cur.execute(
        """
        INSERT INTO eve_spend_ledger (day, track, tier) VALUES (%s, %s, %s), (%s, %s, %s)
        ON CONFLICT (day, track, tier) DO NOTHING
        """,
        (today, track, TOTAL, today, track, tier),
    )


def _spent(cur, today: date, track: str, tier: str, lock: bool = False) -> float:
    cur.execute(
        "SELECT spent_cents FROM eve_spend_ledger WHERE day = %s AND track = %s AND tier = %s"
        + (" FOR UPDATE" if lock else ""),
        (today, track, tier),
    )
    row = cur.fetchone()
    return float(row["spent_cents"]) if row else 0.0


def _add(cur, today: date, track: str, tier: str, cents: float, calls: int) -> None:
    cur.execute(
        """
        UPDATE eve_spend_ledger
           SET spent_cents = spent_cents + %s, calls = calls + %s, updated_at = now()
         WHERE day = %s AND track = %s AND tier IN (%s, %s)
        """,
        (cents, calls, today, track, TOTAL, tier),
    )


def _new_crossings(cur, today: date, track: str, spent: float, cap: float) -> list[Crossing]:
    """Record and return thresholds newly reached today for this track."""
    if cap <= 0:
        pct = 100.0 if spent > 0 else 0.0
    else:
        pct = spent / cap * 100.0
    crossings = []
    scope = f"track:{track}"
    for threshold in THRESHOLDS:
        if pct < threshold:
            break
        cur.execute(
            """
            INSERT INTO eve_alerts_sent (day, scope, threshold) VALUES (%s, %s, %s)
            ON CONFLICT DO NOTHING RETURNING threshold
            """,
            (today, scope, threshold),
        )
        if cur.fetchone():
            crossings.append(Crossing(scope, threshold, spent, cap))
    return crossings


def reserve(track: str, tier: str, est_cents: float, provider: str | None = None) -> tuple[Reservation | None, list[Crossing]]:
    """Reserve est_cents for a call about to be made. Returns (reservation or
    None when denied, newly crossed alert thresholds). Sync: call it with
    asyncio.to_thread from async code."""
    if track not in TRACKS or tier == TOTAL:
        raise ValueError(f"bad track/tier: {track}/{tier}")
    today = _today()
    if not enabled():
        return Reservation(track, tier, est_cents, today, governed=False), []
    if provider and not provider_available(provider):
        logger.info("eve: reserve denied, breaker open provider=%s", provider)
        return None, []
    try:
        reason = blocked_reason(track, tier, provider)
        if reason:
            logger.info("eve: reserve denied by kill switch %s (%s/%s)", reason, track, tier)
            return None, []
        cfg = get_budget_config()
        revenue = monthly_revenue_cents(cfg)
        with get_db() as conn:
            with conn.cursor() as cur:
                _ensure_rows(cur, today, track, tier)
                total_spent = _spent(cur, today, track, TOTAL, lock=True)
                tier_spent = _spent(cur, today, track, tier)
                caps = daily_caps(track, _month_spent_before(cur, track, today), today, cfg, revenue)
                tier_cap = caps.get(tier)
                if total_spent + est_cents > caps[TOTAL] or (tier_cap is not None and tier_spent + est_cents > tier_cap):
                    logger.info(
                        "eve: reserve denied by cap track=%s tier=%s est=%.3f spent=%.3f/%.3f",
                        track, tier, est_cents, total_spent, caps[TOTAL],
                    )
                    return None, _new_crossings(cur, today, track, max(total_spent, caps[TOTAL]), caps[TOTAL])
                _add(cur, today, track, tier, est_cents, 1)
                crossings = _new_crossings(cur, today, track, total_spent + est_cents, caps[TOTAL])
        return Reservation(track, tier, est_cents, today), crossings
    except Exception:
        logger.exception("eve: reserve failed, denying (fail closed)")
        return None, []


def settle(res: Reservation, actual_cents: float) -> None:
    """Replace the reserved estimate with the actual cost."""
    if not res.governed:
        return
    delta = actual_cents - res.est_cents
    if delta == 0:
        return
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                _add(cur, res.day, res.track, res.tier, delta, 0)
    except Exception:
        logger.exception("eve: settle failed track=%s tier=%s", res.track, res.tier)


def release(res: Reservation) -> None:
    """The call failed: give the reservation back."""
    if not res.governed:
        return
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                _add(cur, res.day, res.track, res.tier, -res.est_cents, -1)
    except Exception:
        logger.exception("eve: release failed track=%s tier=%s", res.track, res.tier)


def record_spend(track: str, tier: str, cents: float) -> list[Crossing]:
    """Record a cost already incurred (e.g. planner and recipe text calls),
    without a cap check. Returns newly crossed thresholds."""
    if not enabled() or cents <= 0:
        return []
    today = _today()
    try:
        cfg = get_budget_config()
        revenue = monthly_revenue_cents(cfg)
        with get_db() as conn:
            with conn.cursor() as cur:
                _ensure_rows(cur, today, track, tier)
                _add(cur, today, track, tier, cents, 1)
                spent = _spent(cur, today, track, TOTAL)
                caps = daily_caps(track, _month_spent_before(cur, track, today), today, cfg, revenue)
                return _new_crossings(cur, today, track, spent, caps[TOTAL])
    except Exception:
        logger.exception("eve: record_spend failed track=%s tier=%s", track, tier)
        return []


async def record_text_spend(track: str, interaction_type: str, input_tokens: int, output_tokens: int,
                            tier: str = "brief") -> None:
    """Record an EVE text call (planner, recipe, brief; QA uses tier 'qa'). These
    calls are not charged to a learner, so without this their cost is
    invisible. Never raises."""
    if not enabled():
        return
    try:
        import asyncio

        from app.services.provider_service import cost_for_tokens, get_config

        cents = cost_for_tokens(get_config(interaction_type)["model"], input_tokens, output_tokens)
        crossings = await asyncio.to_thread(record_spend, track, tier, cents)
        await send_alerts(crossings)
    except Exception:
        logger.exception("eve: record_text_spend failed for %s", interaction_type)


def track_open(track: str) -> bool:
    """Cheap pre-check before starting work for a track (no lock, no write):
    False when a switch covers the track or today's total is used up."""
    if not enabled():
        return True
    try:
        if blocked_reason(track):
            return False
        today = _today()
        cfg = get_budget_config()
        revenue = monthly_revenue_cents(cfg)
        with get_db() as conn:
            with conn.cursor() as cur:
                spent = _spent(cur, today, track, TOTAL)
                caps = daily_caps(track, _month_spent_before(cur, track, today), today, cfg, revenue)
        return spent < caps[TOTAL]
    except Exception:
        logger.warning("eve: track_open check failed, allowing planning", exc_info=True)
        return True


# ── Reporting ─────────────────────────────────────────────────────────────────

def budget_status() -> dict:
    """Admin view: config, caps, today's ledger, month-to-date, switches."""
    today = _today()
    cfg = get_budget_config()
    revenue = monthly_revenue_cents(cfg)
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT track, tier, spent_cents, calls FROM eve_spend_ledger WHERE day = %s ORDER BY track, tier",
                (today,),
            )
            ledger = [
                {"track": r["track"], "tier": r["tier"], "spent_cents": float(r["spent_cents"]), "calls": r["calls"]}
                for r in cur.fetchall()
            ]
            tracks = {}
            for track in TRACKS:
                before = _month_spent_before(cur, track, today)
                tracks[track] = {
                    "month_spent_before_today_cents": before,
                    "daily_caps_cents": daily_caps(track, before, today, cfg, revenue),
                }
    return {
        "enabled": enabled(),
        "day": today.isoformat(),
        "config": cfg,
        "monthly_revenue_cents": revenue,
        "monthly_caps_cents": monthly_caps(cfg, revenue),
        "tracks": tracks,
        "ledger_today": ledger,
        "kill_switches": list_kill_switches(),
        "breakers_open": [p for p in _provider_open_until if not provider_available(p)],
    }


def global_spend_status(today: date | None = None) -> dict:
    """Total AI spend this month vs month-to-date revenue. EVE text calls
    (tiers 'brief' and 'qa') are added because they are not in token_usage; EVE images
    charged to a learner already are, so other tiers are not added."""
    today = today or _today()
    cfg = get_budget_config()
    revenue = monthly_revenue_cents(cfg)
    days = calendar.monthrange(today.year, today.month)[1]
    revenue_mtd = revenue * today.day / days
    month_start = today.replace(day=1)
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COALESCE(SUM(estimated_cost_cents), 0) AS s FROM token_usage WHERE period_start = %s",
                (month_start,),
            )
            spend = float(cur.fetchone()["s"])
            cur.execute(
                "SELECT COALESCE(SUM(spent_cents), 0) AS s FROM eve_spend_ledger WHERE tier IN ('brief', 'qa') AND day >= %s",
                (month_start,),
            )
            spend += float(cur.fetchone()["s"])
    ratio_pct = (spend / revenue_mtd * 100.0) if revenue_mtd > 0 else None
    return {
        "spend_cents": spend,
        "revenue_mtd_cents": revenue_mtd,
        "ratio_pct": ratio_pct,
        "alarm_pct": cfg["global_ai_alarm_pct"],
        # No revenue yet -> floor-only mode, never a breach (section 6.1).
        "breach": ratio_pct is not None and ratio_pct >= cfg["global_ai_alarm_pct"],
    }


# ── Alerts ────────────────────────────────────────────────────────────────────

async def send_alerts(crossings: list[Crossing]) -> None:
    """Email admins once per scope/threshold/day. Never raises."""
    if not crossings:
        return
    try:
        import html

        from app.services.ai_alert_service import _get_admin_recipients
        from app.services.email_service import send_email

        admins = _get_admin_recipients()
        env = settings.ENVIRONMENT
        for c in crossings:
            stop_note = (
                "Generated images have stopped for the rest of the day; cached and code-drawn visuals still work."
                if c.threshold >= 100 else "Nothing has stopped yet."
            )
            subject = f"[ECALT {env}] EVE {c.scope} at {c.threshold}% of its limit"
            text = (
                f"EVE spend for {c.scope} has reached {c.threshold}% of its limit: "
                f"{c.spent_cents:.2f}c of {c.cap_cents:.2f}c. {stop_note}\n\n"
                "Caps and kill switches: GET /api/v1/admin/eve/budget"
            )
            body = f"<p style=\"font-family:sans-serif\">{html.escape(text).replace(chr(10), '<br>')}</p>"
            for admin in admins:
                await send_email(to=admin["email"], subject=subject, html_body=body, text_body=text, uid=admin["uid"])
            logger.warning("eve: budget alert %s %s%% sent to %d admins", c.scope, c.threshold, len(admins))
    except Exception:
        logger.exception("eve: failed to send budget alerts")


async def run_global_check() -> dict:
    """Daily job: stop T2 while total AI spend is over the global alarm, and
    lift that stop (only one this job set) once it is back under."""
    status = global_spend_status()
    try:
        switches = {s["scope"]: s for s in list_kill_switches()}
        t2 = switches.get("tier:T2")
        if status["breach"]:
            if not (t2 and t2["tripped"]):
                set_kill_switch("tier:T2", True, GLOBAL_CAP_REASON, "eve_global_check")
            today = _today()
            with get_db() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO eve_alerts_sent (day, scope, threshold) VALUES (%s, 'global', 100) "
                        "ON CONFLICT DO NOTHING RETURNING threshold",
                        (today,),
                    )
                    first = cur.fetchone() is not None
            if first:
                await send_alerts([Crossing("global AI spend vs revenue", 100, status["spend_cents"], status["revenue_mtd_cents"])])
        elif t2 and t2["tripped"] and t2["reason"] == GLOBAL_CAP_REASON:
            set_kill_switch("tier:T2", False, None, "eve_global_check")
    except Exception:
        logger.exception("eve: global check failed")
    return status
