import asyncio
import logging
import threading
import time
from datetime import date
from typing import Optional

from app.core.database import get_db
from app.services.provider_service import cost_for_tokens, cost_for_images

logger = logging.getLogger(__name__)

# Budget-alert thresholds (fraction of the school's monthly pool) → the column
# on school_usage that dedupes each one per month (stamped once when crossed).
_BUDGET_ALERT_THRESHOLDS = ((1.0, 100, "alert_100_at"), (0.8, 80, "alert_80_at"))


# ── School students ───────────────────────────────────────────────────────────
# School students have no subscription of their own: their AI use is funded and
# capped by their school (schools.monthly_ai_budget_cents) with per-student daily
# caps (school settings), never the individual free-trial plan. See
# plans/school-courses/REVIEW.md (H1) and TRACKER SC-504.

# uid -> (school_id | None, monthly_budget_cents, settings dict, cached_at). A
# student's school never changes; budget/settings tolerate up to the TTL stale.
_student_school_cache: dict[str, tuple] = {}
_STUDENT_SCHOOL_TTL = 60.0


def invalidate_student_school(uid: Optional[str] = None) -> None:
    """Drop cached school budget/settings for a student (or all). Call after a
    school's budget or settings change."""
    if uid is None:
        _student_school_cache.clear()
    else:
        _student_school_cache.pop(uid, None)


def _student_school(uid: str) -> Optional[tuple]:
    """(school_id, monthly_budget_cents, settings) for an active student of an
    open school, else None. Cached; fails closed (None) on a DB error."""
    now = time.monotonic()
    cached = _student_school_cache.get(uid)
    if cached is not None and now - cached[3] < _STUDENT_SCHOOL_TTL:
        return cached[:3]
    from app.core.school_auth import OPEN_SCHOOL_STATUSES
    from app.services.school_service import effective_settings
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT s.id::text AS school_id, s.monthly_ai_budget_cents, s.settings
                      FROM school_students ss
                      JOIN schools s ON s.id = ss.school_id
                     WHERE ss.uid = %s AND ss.status = 'active' AND s.status = ANY(%s)
                    """,
                    (uid, list(OPEN_SCHOOL_STATUSES)),
                )
                row = cur.fetchone()
    except Exception:
        return cached[:3] if cached is not None else None
    if not row:
        resolved = (None, 0.0, effective_settings(None))
    else:
        resolved = (row["school_id"], float(row["monthly_ai_budget_cents"] or 0.0),
                    effective_settings(row["settings"]))
    _student_school_cache[uid] = resolved + (now,)
    return resolved


def _student_daily_counts(uid: str) -> tuple[int, int]:
    """(tutor_messages, quiz_sets) used by the student today (UTC)."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT tutor_messages, quiz_sets FROM school_student_daily_usage
                 WHERE student_uid = %s AND day = (now() AT TIME ZONE 'UTC')::date
                """,
                (uid,),
            )
            row = cur.fetchone()
    return (int(row["tutor_messages"]), int(row["quiz_sets"])) if row else (0, 0)


def _check_student_budget(uid: str, context: str) -> tuple[bool, str]:
    """School-funded budget for a student. Blocks when the school has no AI
    allowance, the monthly pool is spent, or the per-student daily cap is hit."""
    school = _student_school(uid)
    if not school or not school[0]:
        return False, "school_budget_exhausted"
    school_id, budget_cents, s = school
    if budget_cents <= 0:
        return False, "school_budget_exhausted"
    period_start = date.today().replace(day=1)
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT cost_cents FROM school_usage WHERE school_id = %s AND period_start = %s",
                (school_id, period_start),
            )
            row = cur.fetchone()
    if row and float(row["cost_cents"]) >= budget_cents:
        return False, "school_budget_exhausted"
    tutor_used, quiz_used = _student_daily_counts(uid)
    if context == "chat":
        if tutor_used >= int(s["student_daily_tutor_messages"]):
            return False, "school_daily_limit_reached"
    elif quiz_used >= int(s["student_daily_quiz_sets"]):
        return False, "school_daily_limit_reached"
    return True, "ok"


_SCHOOL_BUDGET_REASONS = {"school_budget_exhausted", "school_daily_limit_reached"}


def budget_error_detail(reason: str) -> dict:
    """The 402 `detail` for a blocked AI call. School students can't upgrade, so
    they get a friendly message instead of an upgrade link."""
    if reason == "school_budget_exhausted":
        return {"error": reason,
                "message": "Your class has used up its AI help for now. Ask your teacher."}
    if reason == "school_daily_limit_reached":
        return {"error": reason,
                "message": "You've used all your AI help for today. Try again tomorrow."}
    return {"error": reason, "upgrade_url": "/pricing"}


def check_school_budget(school_id: str) -> tuple[bool, str]:
    """Staff-triggered AI (course generation) bills the school's monthly pool,
    not any individual's plan. Blocks when the school has no allowance or the
    month's pool is spent. Fails closed on a DB error."""
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT monthly_ai_budget_cents FROM schools WHERE id = %s", (school_id,))
                row = cur.fetchone()
                budget = float(row["monthly_ai_budget_cents"]) if row and row["monthly_ai_budget_cents"] else 0.0
                if budget <= 0:
                    return False, "school_budget_exhausted"
                cur.execute(
                    "SELECT cost_cents FROM school_usage WHERE school_id = %s AND period_start = %s",
                    (school_id, date.today().replace(day=1)),
                )
                used = cur.fetchone()
    except Exception:
        logger.exception("check_school_budget failed for %s", school_id)
        return False, "school_budget_exhausted"
    if used and float(used["cost_cents"]) >= budget:
        return False, "school_budget_exhausted"
    return True, "ok"


def _accrue_course_usage(cur, school_id: str, journey_id: str, period_start, cost_cents: float,
                         input_tokens: int, output_tokens: int) -> None:
    """Break a school AI charge down by course (SC-706), in the caller's txn."""
    cur.execute(
        """
        INSERT INTO school_course_usage (school_id, journey_id, period_start, cost_cents, input_tokens, output_tokens)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (school_id, journey_id, period_start) DO UPDATE SET
            cost_cents    = school_course_usage.cost_cents + EXCLUDED.cost_cents,
            input_tokens  = school_course_usage.input_tokens + EXCLUDED.input_tokens,
            output_tokens = school_course_usage.output_tokens + EXCLUDED.output_tokens
        """,
        (school_id, journey_id, period_start, cost_cents, input_tokens, output_tokens),
    )


def record_school_usage(school_id: str, input_tokens: int, output_tokens: int, model: str,
                        journey_id: Optional[str] = None) -> None:
    """Accrue a staff-triggered model call to the school's monthly pool, and (when
    a course is in context) to that course's per-course spend (SC-706)."""
    cost_cents = cost_for_tokens(model, input_tokens, output_tokens)
    period_start = date.today().replace(day=1)
    alerts: list = []
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO school_usage (school_id, period_start, cost_cents, input_tokens, output_tokens)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (school_id, period_start) DO UPDATE SET
                        cost_cents    = school_usage.cost_cents + EXCLUDED.cost_cents,
                        input_tokens  = school_usage.input_tokens + EXCLUDED.input_tokens,
                        output_tokens = school_usage.output_tokens + EXCLUDED.output_tokens
                    RETURNING cost_cents
                    """,
                    (school_id, period_start, cost_cents, input_tokens, output_tokens),
                )
                total = float(cur.fetchone()["cost_cents"])
                if journey_id:
                    _accrue_course_usage(cur, school_id, journey_id, period_start,
                                         cost_cents, input_tokens, output_tokens)
                alerts = _school_budget_alerts(cur, school_id, period_start, total)
    except Exception:
        logger.warning("record_school_usage failed for %s", school_id, exc_info=True)
    _send_budget_alerts(alerts)


def record_school_image_usage(school_id: str, model: str, count: int = 1,
                              journey_id: Optional[str] = None) -> None:
    """Accrue a staff-triggered image generation (course hero) to the school's
    monthly pool (and the course's per-course spend when known, SC-706)."""
    cost_cents = cost_for_images(model, count)
    period_start = date.today().replace(day=1)
    alerts: list = []
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO school_usage (school_id, period_start, cost_cents, input_tokens, output_tokens)
                    VALUES (%s, %s, %s, 0, 0)
                    ON CONFLICT (school_id, period_start) DO UPDATE SET
                        cost_cents = school_usage.cost_cents + EXCLUDED.cost_cents
                    RETURNING cost_cents
                    """,
                    (school_id, period_start, cost_cents),
                )
                total = float(cur.fetchone()["cost_cents"])
                if journey_id:
                    _accrue_course_usage(cur, school_id, journey_id, period_start, cost_cents, 0, 0)
                alerts = _school_budget_alerts(cur, school_id, period_start, total)
    except Exception:
        logger.warning("record_school_image_usage failed for %s", school_id, exc_info=True)
    _send_budget_alerts(alerts)


# ── Budget alert emails (SC-504) ──────────────────────────────────────────────
# When the month's school spend crosses 80% or 100% of the pool, email the
# school admins — once per threshold per month. The crossing is detected inside
# the usage-recording transaction (so the dedup is atomic) and the email is sent
# after commit, off the request path.

def _school_budget_alerts(cur, school_id: str, period_start, new_cost_cents: float) -> list:
    """Claim any newly-crossed budget threshold for the month (atomic + deduped)
    and return the alert payloads to email after the transaction commits."""
    cur.execute("SELECT name, monthly_ai_budget_cents FROM schools WHERE id = %s", (school_id,))
    row = cur.fetchone()
    if not row or not row["monthly_ai_budget_cents"]:
        return []
    budget = float(row["monthly_ai_budget_cents"])
    if budget <= 0:
        return []
    pct = new_cost_cents / budget
    fired = []
    for frac, percent, col in _BUDGET_ALERT_THRESHOLDS:
        if pct < frac:
            continue
        # Stamp the marker only if it's still null — the row that wins sends the
        # email. Lower thresholds are stamped too (subsumed) so they never fire
        # afterwards, but only the highest crossed threshold emails.
        cur.execute(
            f"UPDATE school_usage SET {col} = now() "
            f"WHERE school_id = %s AND period_start = %s AND {col} IS NULL RETURNING 1",
            (school_id, period_start))
        claimed = cur.fetchone() is not None
        if claimed and not fired:   # email only the highest threshold crossed now
            fired.append(percent)
    if not fired:
        return []
    cur.execute(
        """SELECT u.uid, u.email FROM school_members sm JOIN users u ON u.uid = sm.uid
            WHERE sm.school_id = %s AND sm.status = 'active'
              AND sm.role IN ('owner', 'admin') AND u.email IS NOT NULL""",
        (school_id,))
    recipients = [(r["uid"], r["email"]) for r in cur.fetchall()]
    return [{"school_name": row["name"], "percent": max(fired), "spent_cents": new_cost_cents,
             "budget_cents": budget, "recipients": recipients}]


def _send_budget_alerts(alerts: list) -> None:
    """Deliver budget-alert emails off the request path. Runs in a daemon thread
    with its own event loop, so it works whether the caller is the sync job
    worker or an async endpoint, and never blocks or fails usage recording."""
    if not alerts:
        return

    def _run():
        from app.services import email_service

        async def _go():
            for a in alerts:
                for uid, email in a["recipients"]:
                    try:
                        await email_service.send_school_budget_alert_email(
                            email, uid, a["school_name"], a["percent"], a["spent_cents"], a["budget_cents"])
                    except Exception:
                        logger.warning("budget alert email failed for %s", a["school_name"], exc_info=True)

        try:
            asyncio.run(_go())
        except Exception:
            logger.warning("budget alert delivery failed", exc_info=True)

    threading.Thread(target=_run, name="budget-alert", daemon=True).start()


def get_user_plan(uid: str) -> dict:
    """Return plan_configs row for user. Defaults to free_trial.

    A child with no subscription of their own inherits their linked parent's
    Family plan (seat-capped: only the first max_seats-1 children by link age).
    """
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT pc.* FROM plan_configs pc
                WHERE pc.plan_id = COALESCE(
                    (SELECT plan_id FROM subscriptions
                     WHERE uid = %(uid)s AND status IN ('active', 'trialing')
                     LIMIT 1),
                    (SELECT s.plan_id
                       FROM family_links fl
                       JOIN subscriptions s ON s.uid = fl.parent_uid
                        AND s.status IN ('active', 'trialing') AND s.plan_id = 'family'
                      WHERE fl.child_uid = %(uid)s AND fl.status = 'active'
                        AND (SELECT count(*) FROM family_links fl2
                              WHERE fl2.parent_uid = fl.parent_uid
                                AND fl2.status = 'active'
                                AND fl2.created_at <= fl.created_at)
                            <= (SELECT max_seats - 1 FROM plan_configs WHERE plan_id = 'family')
                      LIMIT 1),
                    -- A parent-managed profile has no subscription of its own and
                    -- uses the account holder's plan, whatever it is.
                    (SELECT s.plan_id
                       FROM family_links fl
                       JOIN users cu ON cu.uid = fl.child_uid AND cu.profile_type = 'profile'
                       JOIN subscriptions s ON s.uid = fl.parent_uid
                        AND s.status IN ('active', 'trialing')
                      WHERE fl.child_uid = %(uid)s AND fl.status = 'active'
                      LIMIT 1),
                    'free_trial'
                )
                """,
                {"uid": uid},
            )
            return dict(cur.fetchone())


def get_family_member_uids(uid: str) -> list[str]:
    """All uids sharing this user's family budget: the subscribing parent plus
    active linked children. Returns [uid] for anyone outside a family."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT parent_uid FROM family_links WHERE child_uid = %s AND status = 'active'",
                (uid,),
            )
            row = cur.fetchone()
            root = row["parent_uid"] if row else uid
            cur.execute(
                "SELECT child_uid FROM family_links WHERE parent_uid = %s AND status = 'active' "
                "ORDER BY created_at",
                (root,),
            )
            children = [r["child_uid"] for r in cur.fetchall()]
    return [root] + children


def get_family_spend_cents(member_uids: list[str]) -> float:
    """Combined current-month spend across family members (shared budget)."""
    period_start = date.today().replace(day=1)
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COALESCE(sum(estimated_cost_cents), 0) AS spent "
                "FROM token_usage WHERE uid = ANY(%s) AND period_start = %s",
                (member_uids, period_start),
            )
            row = cur.fetchone()
    return float(row["spent"] if row else 0.0)


def get_current_usage(uid: str) -> dict:
    """Return token_usage row for the current billing month."""
    period_start = date.today().replace(day=1)
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM token_usage WHERE uid = %s AND period_start = %s",
                (uid, period_start),
            )
            row = cur.fetchone()
            if row:
                return dict(row)
    return {
        "uid": uid,
        "period_start": period_start,
        "input_tokens": 0,
        "output_tokens": 0,
        "estimated_cost_cents": 0.0,
        "message_count": 0,
    }


def count_lifetime_messages(uid) -> int:
    """User messages sent by one uid, or by every uid in a list (a family pool)."""
    uids = [uid] if isinstance(uid, str) else list(uid)
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) AS n FROM conversation_messages
                WHERE conversation_id IN (SELECT id FROM conversations WHERE uid = ANY(%s))
                  AND role = 'user'
                """,
                (uids,),
            )
            return cur.fetchone()["n"]


def billing_uid(uid: str) -> str:
    """The uid whose plan and coupons pay for this one: the account holder for a
    parent-managed profile (no per-child free trial), otherwise the uid itself."""
    if not uid or not uid.startswith("prof_"):
        return uid
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT parent_uid FROM family_links WHERE child_uid = %s AND status = 'active'",
                    (uid,),
                )
                row = cur.fetchone()
        return row["parent_uid"] if row else uid
    except Exception:
        return uid


def get_profile_pool(uid: str) -> list[str]:
    """The account holder plus their parent-managed profiles: one shared budget and
    one shared free-trial allowance on every plan. Teens with their own login are
    not included (they have their own plan); [uid] when there are no profiles."""
    root = billing_uid(uid)
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT fl.child_uid FROM family_links fl
                      JOIN users u ON u.uid = fl.child_uid AND u.profile_type = 'profile'
                     WHERE fl.parent_uid = %s AND fl.status = 'active'
                     ORDER BY fl.created_at
                    """,
                    (root,),
                )
                kids = [r["child_uid"] for r in cur.fetchall()]
    except Exception:
        return [uid]
    return [root] + kids if kids else [uid]


def _budget_members(uid: str, plan: dict) -> list[str]:
    """Uids whose usage counts against uid's budget."""
    if plan["plan_id"] == "family":
        return get_family_member_uids(uid)
    return get_profile_pool(uid)


def get_coupon_extras(uid: str) -> dict:
    """Return summed active coupon benefits for a user: extra_credits_cents, bonus_messages."""
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        COALESCE(SUM(credit_applied_cents), 0) AS extra_credits,
                        COALESCE(SUM(bonus_messages_applied), 0) AS bonus_messages
                    FROM coupon_redemptions
                    WHERE uid = %s
                      AND (credit_expires_at IS NULL OR credit_expires_at > now())
                    """,
                    (uid,),
                )
                row = cur.fetchone()
                return {
                    "extra_credits_cents": float(row["extra_credits"]),
                    "bonus_messages": int(row["bonus_messages"]),
                }
    except Exception:
        return {"extra_credits_cents": 0.0, "bonus_messages": 0}


def check_budget(uid: str, context: str = "ai") -> tuple[bool, str]:
    """
    Returns (allowed, reason).
    context='chat'  → free trial uses message count gate; paid uses token budget.
    context='ai'    → all plans use token budget (step content, explore, etc.).
    School students are funded by their school, not the individual plan.
    """
    from app.core.school_auth import is_school_student_uid
    if is_school_student_uid(uid):
        return _check_student_budget(uid, context)

    plan = get_user_plan(uid)
    extras = get_coupon_extras(billing_uid(uid))
    members = _budget_members(uid, plan)

    if plan["plan_id"] == "free_trial" and context == "chat":
        base_limit = plan.get("lifetime_message_limit") or 6
        total_limit = base_limit + extras["bonus_messages"]
        used = count_lifetime_messages(members if len(members) > 1 else uid)
        if used >= total_limit:
            logger.warning(
                "budget.blocked",
                extra={
                    "uid": uid,
                    "reason": "free_trial_exhausted",
                    "messages_used": used,
                    "messages_limit": total_limit,
                },
            )
            return False, "free_trial_exhausted"
        logger.debug(
            "budget.check_ok",
            extra={
                "uid": uid,
                "context": context,
                "plan": plan["plan_id"],
                "messages_used": used,
                "messages_limit": total_limit,
                "messages_remaining": total_limit - used,
            },
        )
        return True, "ok"

    # Token budget gate (free trial non-chat + all paid plans).
    # Family plans share one budget across parent + linked children.
    spent = None
    if len(members) > 1:
        spent = get_family_spend_cents(members)
    if spent is None:
        spent = get_current_usage(uid)["estimated_cost_cents"]
    base_budget = float(plan.get("token_budget_cents") or 20.0)
    total_budget = base_budget + extras["extra_credits_cents"]
    remaining = total_budget - spent

    if spent >= total_budget:
        logger.warning(
            "budget.blocked",
            extra={
                "uid": uid,
                "reason": "budget_exhausted",
                "plan": plan["plan_id"],
                "spent_cents": round(spent, 4),
                "budget_cents": round(total_budget, 2),
            },
        )
        return False, "budget_exhausted"

    logger.debug(
        "budget.check_ok",
        extra={
            "uid": uid,
            "context": context,
            "plan": plan["plan_id"],
            "spent_cents": round(spent, 4),
            "budget_cents": round(total_budget, 2),
            "remaining_cents": round(remaining, 4),
            "pct_used": round(spent / total_budget * 100, 1) if total_budget > 0 else 0.0,
        },
    )
    return True, "ok"


def record_usage(
    uid: str,
    input_tokens: int,
    output_tokens: int,
    model: str,
    interaction_type: str = "unknown",
    cached_input_tokens: int = 0,
    journey_id: Optional[str] = None,
) -> None:
    """Upsert token_usage for the current billing month and log budget status."""
    cost_cents = cost_for_tokens(model, input_tokens, output_tokens)
    period_start = date.today().replace(day=1)
    school_alerts: list = []
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO token_usage (uid, period_start, input_tokens, output_tokens, estimated_cost_cents, message_count, cached_input_tokens)
                    VALUES (%s, %s, %s, %s, %s, 1, %s)
                    ON CONFLICT (uid, period_start) DO UPDATE SET
                        input_tokens          = token_usage.input_tokens + EXCLUDED.input_tokens,
                        output_tokens         = token_usage.output_tokens + EXCLUDED.output_tokens,
                        estimated_cost_cents  = token_usage.estimated_cost_cents + EXCLUDED.estimated_cost_cents,
                        message_count         = token_usage.message_count + 1,
                        cached_input_tokens   = token_usage.cached_input_tokens + EXCLUDED.cached_input_tokens,
                        updated_at            = now()
                    RETURNING estimated_cost_cents, message_count
                    """,
                    (uid, period_start, input_tokens, output_tokens, cost_cents, cached_input_tokens),
                )
                row = cur.fetchone()
                spent_cents = float(row["estimated_cost_cents"]) if row else cost_cents

                cur.execute(
                    """
                    INSERT INTO usage_by_interaction
                        (uid, period_start, interaction_type, input_tokens, output_tokens,
                         cached_input_tokens, estimated_cost_cents, request_count)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 1)
                    ON CONFLICT (uid, period_start, interaction_type) DO UPDATE SET
                        input_tokens         = usage_by_interaction.input_tokens + EXCLUDED.input_tokens,
                        output_tokens        = usage_by_interaction.output_tokens + EXCLUDED.output_tokens,
                        cached_input_tokens  = usage_by_interaction.cached_input_tokens + EXCLUDED.cached_input_tokens,
                        estimated_cost_cents = usage_by_interaction.estimated_cost_cents + EXCLUDED.estimated_cost_cents,
                        request_count        = usage_by_interaction.request_count + 1,
                        updated_at           = now()
                    """,
                    (uid, period_start, interaction_type, input_tokens, output_tokens,
                     cached_input_tokens, cost_cents),
                )

                # School students: accrue the spend to the school's monthly pool
                # and bump the per-student daily tutor/quiz counter.
                from app.core.school_auth import is_school_student_uid
                if is_school_student_uid(uid):
                    school = _student_school(uid)
                    if school and school[0]:
                        cur.execute(
                            """
                            INSERT INTO school_usage (school_id, period_start, cost_cents,
                                                      input_tokens, output_tokens)
                            VALUES (%s, %s, %s, %s, %s)
                            ON CONFLICT (school_id, period_start) DO UPDATE SET
                                cost_cents    = school_usage.cost_cents + EXCLUDED.cost_cents,
                                input_tokens  = school_usage.input_tokens + EXCLUDED.input_tokens,
                                output_tokens = school_usage.output_tokens + EXCLUDED.output_tokens
                            RETURNING cost_cents
                            """,
                            (school[0], period_start, cost_cents, input_tokens, output_tokens),
                        )
                        school_total = float(cur.fetchone()["cost_cents"])
                        if journey_id:
                            _accrue_course_usage(cur, school[0], journey_id, period_start,
                                                 cost_cents, input_tokens, output_tokens)
                        school_alerts = _school_budget_alerts(cur, school[0], period_start, school_total)
                        col = ("tutor_messages" if interaction_type in ("journey_tutor", "daily_chat")
                               else "quiz_sets" if interaction_type == "quiz" else None)
                        if col:
                            cur.execute(
                                f"""
                                INSERT INTO school_student_daily_usage
                                    (student_uid, school_id, day, {col})
                                VALUES (%s, %s, (now() AT TIME ZONE 'UTC')::date, 1)
                                ON CONFLICT (student_uid, day) DO UPDATE SET
                                    {col} = school_student_daily_usage.{col} + 1
                                """,
                                (uid, school[0]),
                            )

        _send_budget_alerts(school_alerts)

        try:
            plan = get_user_plan(uid)
            extras = get_coupon_extras(billing_uid(uid))
            base_budget = float(plan.get("token_budget_cents") or 20.0)
            total_budget = base_budget + extras["extra_credits_cents"]
            remaining = total_budget - spent_cents
            pct_used = round(spent_cents / total_budget * 100, 1) if total_budget > 0 else 0.0
            logger.info(
                "budget.usage_recorded",
                extra={
                    "uid": uid,
                    "interaction": interaction_type,
                    "model": model,
                    "in_tok": input_tokens,
                    "out_tok": output_tokens,
                    "call_cost_cents": round(cost_cents, 6),
                    "spent_cents": round(spent_cents, 4),
                    "budget_cents": round(total_budget, 2),
                    "remaining_cents": round(remaining, 4),
                    "pct_used": pct_used,
                    "plan": plan["plan_id"],
                },
            )
        except Exception:
            pass
    except Exception:
        pass


def record_image_usage(
    uid: str,
    model: str,
    count: int = 1,
    interaction_type: str = "journey_image",
    quality: str | None = None,
) -> None:
    """Debit generated images against the same monthly budget as tokens.

    Images have no token counts — only a flat per-image cost — so token columns
    get zeros and estimated_cost_cents carries the whole charge.
    """
    cost_cents = cost_for_images(model, count, quality)
    period_start = date.today().replace(day=1)
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO token_usage (uid, period_start, input_tokens, output_tokens, estimated_cost_cents, message_count, cached_input_tokens)
                    VALUES (%s, %s, 0, 0, %s, 1, 0)
                    ON CONFLICT (uid, period_start) DO UPDATE SET
                        estimated_cost_cents  = token_usage.estimated_cost_cents + EXCLUDED.estimated_cost_cents,
                        message_count         = token_usage.message_count + 1,
                        updated_at            = now()
                    """,
                    (uid, period_start, cost_cents),
                )
                cur.execute(
                    """
                    INSERT INTO usage_by_interaction
                        (uid, period_start, interaction_type, input_tokens, output_tokens,
                         cached_input_tokens, estimated_cost_cents, request_count)
                    VALUES (%s, %s, %s, 0, 0, 0, %s, %s)
                    ON CONFLICT (uid, period_start, interaction_type) DO UPDATE SET
                        estimated_cost_cents = usage_by_interaction.estimated_cost_cents + EXCLUDED.estimated_cost_cents,
                        request_count        = usage_by_interaction.request_count + EXCLUDED.request_count,
                        updated_at           = now()
                    """,
                    (uid, period_start, interaction_type, cost_cents, count),
                )
        logger.info(
            "budget.image_usage_recorded",
            extra={"uid": uid, "interaction": interaction_type, "model": model,
                   "images": count, "call_cost_cents": round(cost_cents, 4)},
        )
    except Exception:
        logger.exception("record_image_usage failed uid=%s", uid)


def get_budget_status(uid: str) -> dict:
    """Return full budget picture for a user."""
    plan = get_user_plan(uid)
    extras = get_coupon_extras(billing_uid(uid))
    members = _budget_members(uid, plan)

    spent = None
    if len(members) > 1:
        spent = get_family_spend_cents(members)
    if spent is None:
        spent = get_current_usage(uid)["estimated_cost_cents"]
    base_budget = float(plan.get("token_budget_cents") or 20.0)
    total_budget = base_budget + extras["extra_credits_cents"]
    remaining = max(0.0, total_budget - spent)
    pct_used = round(spent / total_budget * 100, 1) if total_budget > 0 else 0.0

    result: dict = {
        "plan_id": plan["plan_id"],
        "plan_name": plan.get("name", plan["plan_id"]),
        "token_budget_cents": round(total_budget, 2),
        "spent_cents": round(spent, 4),
        "remaining_cents": round(remaining, 4),
        "pct_used": pct_used,
        "is_limited": spent >= total_budget,
        "coupon_credits_cents": extras["extra_credits_cents"],
        "coupon_bonus_messages": extras["bonus_messages"],
        "lifetime_messages_used": None,
        "lifetime_messages_limit": None,
        "messages_remaining": None,
    }

    if plan["plan_id"] == "free_trial":
        base_limit = plan.get("lifetime_message_limit") or 6
        total_limit = base_limit + extras["bonus_messages"]
        used_messages = count_lifetime_messages(members if len(members) > 1 else uid)
        result["lifetime_messages_used"] = used_messages
        result["lifetime_messages_limit"] = total_limit
        result["messages_remaining"] = max(0, total_limit - used_messages)
        result["is_limited"] = (used_messages >= total_limit) or (spent >= total_budget)

    return result


def get_usage_history(uid: str, months: int = 6) -> list[dict]:
    """Return token_usage rows for the past N months, newest first."""
    months = min(months, 24)
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT period_start, input_tokens, output_tokens,
                       COALESCE(cached_input_tokens, 0) AS cached_input_tokens,
                       estimated_cost_cents, message_count
                FROM token_usage
                WHERE uid = %s
                  AND period_start >= (date_trunc('month', now()) - (%s * interval '1 month'))::date
                ORDER BY period_start DESC
                """,
                (uid, months),
            )
            return [dict(r) for r in cur.fetchall()]


def get_usage_breakdown(uid: str) -> list[dict]:
    """Return per-interaction-type usage for the current billing month, ordered by cost."""
    period_start = date.today().replace(day=1)
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT interaction_type, input_tokens, output_tokens,
                       COALESCE(cached_input_tokens, 0) AS cached_input_tokens,
                       estimated_cost_cents, request_count
                FROM usage_by_interaction
                WHERE uid = %s AND period_start = %s
                ORDER BY estimated_cost_cents DESC
                """,
                (uid, period_start),
            )
            return [dict(r) for r in cur.fetchall()]


def upsert_subscription_from_stripe(
    uid: str,
    plan_id: str,
    stripe_subscription_id: str = None,
    stripe_customer_id: str = None,
    status: str = "active",
    period_start=None,
    period_end=None,
    payment_gateway: str = "stripe",
    razorpay_subscription_id: str = None,
    razorpay_last_payment_id: str = None,
) -> None:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO subscriptions
                  (uid, plan_id, stripe_subscription_id, stripe_customer_id, status,
                   current_period_start, current_period_end, payment_gateway,
                   razorpay_subscription_id, razorpay_last_payment_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (uid) DO UPDATE SET
                    plan_id                  = EXCLUDED.plan_id,
                    stripe_subscription_id   = COALESCE(EXCLUDED.stripe_subscription_id, subscriptions.stripe_subscription_id),
                    stripe_customer_id       = COALESCE(EXCLUDED.stripe_customer_id, subscriptions.stripe_customer_id),
                    status                   = EXCLUDED.status,
                    current_period_start     = EXCLUDED.current_period_start,
                    current_period_end       = EXCLUDED.current_period_end,
                    payment_gateway          = EXCLUDED.payment_gateway,
                    razorpay_subscription_id = COALESCE(EXCLUDED.razorpay_subscription_id, subscriptions.razorpay_subscription_id),
                    razorpay_last_payment_id = COALESCE(EXCLUDED.razorpay_last_payment_id, subscriptions.razorpay_last_payment_id)
                """,
                (uid, plan_id, stripe_subscription_id, stripe_customer_id, status,
                 period_start, period_end, payment_gateway, razorpay_subscription_id,
                 razorpay_last_payment_id),
            )


def get_admin_stats() -> dict:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    (SELECT COUNT(*)          FROM users)                                                      AS total_users,
                    (SELECT COUNT(DISTINCT uid) FROM conversations WHERE started_at >= now() - interval '24 hours') AS dau,
                    (SELECT COUNT(*)          FROM conversation_messages WHERE created_at >= now() - interval '24 hours') AS messages_today,
                    COALESCE((SELECT SUM(estimated_cost_cents) FROM token_usage
                               WHERE period_start = date_trunc('month', now())::date), 0)                     AS monthly_cost_cents
                """
            )
            row = cur.fetchone()
    return {
        "total_users": row["total_users"],
        "dau": row["dau"],
        "messages_today": row["messages_today"],
        "monthly_api_cost_cents": float(row["monthly_cost_cents"]),
    }
