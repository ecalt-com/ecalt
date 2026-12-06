"""EVE Phase 3: routing support (plans/eve-visual-engine, blueprint 4.3, 5.4, 5.7).

- Outbound sanitising: only the brief leaves for an external visual provider
  (retrieval search, image model, embeddings), with contact details and links
  stripped and the length capped. Never learner text, never a uid.
- Provider admission by region (C4): free-tier providers that may train on
  prompts are never used for EEA/CH/UK learners, an unknown region, or an
  audience that may include minors.
- Brief dedup and in-flight claims, so two steps asking for the same visual
  pay once (thundering herd).
- Learner T2 quotas, free vs paid.
- Own-asset similarity search over our image VLOs (pgvector).
- Tier-share report for the Phase 3 acceptance.

DB pieces need migration 029 and run only while EVE_ROUTING_ENABLED /
EVE_OWN_ASSET_SEARCH_ENABLED are on.
"""
import asyncio
import logging
import re
import time

from app.core.config import settings
from app.core.database import get_db
from app.services import eve_cost_governor_service as governor

logger = logging.getLogger(__name__)

SERVABLE_SQL = "(qa_verdict IS NULL OR qa_verdict IN ('auto_approved', 'approved'))"
MINOR_BANDS = frozenset({"kids", "teens", "all"})


def routing_enabled() -> bool:
    return settings.EVE_ROUTING_ENABLED


def own_asset_search_enabled() -> bool:
    return settings.EVE_OWN_ASSET_SEARCH_ENABLED


# ── Outbound sanitising ──────────────────────────────────────────────────────

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_URL = re.compile(r"(https?://|www\.)\S+", re.IGNORECASE)
_PHONE = re.compile(r"\+?\d[\d\s().-]{7,}\d")
_HANDLE = re.compile(r"(?<!\w)@\w{2,}")
OUTBOUND_MAX_CHARS = 400


def sanitize_outbound(text: str | None) -> str:
    text = text or ""
    for pattern in (_EMAIL, _URL, _PHONE, _HANDLE):
        text = pattern.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()[:OUTBOUND_MAX_CHARS]


def outbound_brief(plan) -> str:
    """The only text an external visual provider sees for a plan."""
    return sanitize_outbound(plan.visualDescription or plan.concept.canonicalName)


# ── Provider admission (C4) ──────────────────────────────────────────────────

# free_tier: may use prompts for training / weaker data terms.
PROVIDER_POLICY = {
    "openai": {"free_tier": False},
    "gemini_free": {"free_tier": True},
    "cloudflare_flux": {"free_tier": True},
    "huggingface": {"free_tier": True},
}
_EEA = {
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE", "IT", "LV",
    "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE", "IS", "LI", "NO",
}
RESTRICTED_REGIONS = frozenset(_EEA | {"CH", "GB", "UK"})


def provider_allowed(provider: str, region: str | None, minor: bool) -> bool:
    policy = PROVIDER_POLICY.get(provider)
    if policy is None:
        return False  # unknown providers are never admitted
    if not policy["free_tier"]:
        return True
    if minor or not region:
        return False
    return region.upper() not in RESTRICTED_REGIONS


# ── Brief dedup and in-flight claims ─────────────────────────────────────────

CLAIM_SECONDS = 180


def find_vlo_by_brief(brief_id: str) -> dict | None:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, qa_verdict FROM visual_learning_objects "
                f"WHERE brief_id = %s AND status = 'active' AND {SERVABLE_SQL} "
                "ORDER BY created_at DESC LIMIT 1",
                (brief_id,),
            )
            row = cur.fetchone()
    return dict(row) if row else None


def claim_brief(brief_id: str) -> bool:
    """True when this caller may produce the visual; False while another
    caller holds a live claim for the same brief."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO eve_brief_claims (brief_id, claimed_until)
                VALUES (%s, now() + make_interval(secs => %s))
                ON CONFLICT (brief_id) DO UPDATE SET claimed_until = EXCLUDED.claimed_until
                WHERE eve_brief_claims.claimed_until < now()
                RETURNING brief_id
                """,
                (brief_id, CLAIM_SECONDS),
            )
            return cur.fetchone() is not None


def release_brief(brief_id: str) -> None:
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM eve_brief_claims WHERE brief_id = %s", (brief_id,))
    except Exception:
        logger.warning("eve: releasing brief claim failed", exc_info=True)


async def wait_for_brief(brief_id: str, timeout: float = 30.0, interval: float = 2.0) -> dict | None:
    """Another caller is producing this brief: wait briefly for its result."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await asyncio.sleep(interval)
        found = await asyncio.to_thread(find_vlo_by_brief, brief_id)
        if found:
            return found
    return None


# ── Learner T2 quota ─────────────────────────────────────────────────────────

def learner_t2_limit(uid: str) -> int:
    from app.services.subscription_service import billing_uid, get_user_plan

    cfg = governor.get_budget_config()
    plan_id = get_user_plan(billing_uid(uid)).get("plan_id")
    key = "learner_t2_daily_free" if plan_id in (None, "free_trial") else "learner_t2_daily_paid"
    return int(cfg.get(key, 0))


def consume_learner_t2(uid: str) -> bool:
    """Take one T2 generation from today's allowance of the paying account.
    Fails closed (False) on any error: the cheaper tiers still run."""
    try:
        from app.services.subscription_service import billing_uid

        limit = learner_t2_limit(uid)
        if limit <= 0:
            return False
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO eve_learner_quota (uid, day, t2_count) VALUES (%s, current_date, 1)
                    ON CONFLICT (uid, day) DO UPDATE SET t2_count = eve_learner_quota.t2_count + 1
                    WHERE eve_learner_quota.t2_count < %s
                    RETURNING t2_count
                    """,
                    (billing_uid(uid), limit),
                )
                return cur.fetchone() is not None
    except Exception:
        logger.exception("eve: learner quota check failed")
        return False


# ── Own-asset similarity search ──────────────────────────────────────────────

IMAGE_MODALITIES = ("retrieved_image", "generated_image")
_vector_schema_cache: list[str] = []


def _vector_schema() -> str:
    """Schema pgvector is installed in (Supabase: extensions)."""
    if not _vector_schema_cache:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT extnamespace::regnamespace::text AS s FROM pg_extension WHERE extname = 'vector'")
                row = cur.fetchone()
        if not row:
            raise RuntimeError("pgvector is not installed")
        schema = row["s"] if isinstance(row, dict) else row[0]
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", schema):
            raise RuntimeError("unexpected pgvector schema")
        _vector_schema_cache.append(schema)
    return _vector_schema_cache[0]


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in vector) + "]"


def compatible_bands(grade_band: str) -> list[str]:
    """An image QA'd for a young audience suits anyone; an adults-only image
    only adults."""
    return ["adults", "kids", "teens", "all"] if grade_band == "adults" else ["kids", "teens", "all"]


async def embed_brief(text: str) -> list[float] | None:
    from app.services.provider_service import embed

    try:
        vector, tokens = await embed("visual_embedding", sanitize_outbound(text))
    except Exception:
        logger.warning("eve: brief embedding failed", exc_info=True)
        return None
    await governor.record_text_spend("A", "visual_embedding", tokens, 0)
    return vector


def find_similar_vlos(vector: list[float], grade_band: str, min_similarity: float, limit: int = 3) -> list[dict]:
    """Candidates only. Embedding similarity cannot tell a red blood cell
    from a white one (0.82 measured, above real paraphrases at 0.65-0.85),
    so every candidate must still pass verify_own_asset before reuse."""
    schema = _vector_schema()
    sql = f"""
        SELECT v.id, v.modality, v.qa_verdict, a.external_url AS asset_url,
               1 - (v.brief_embedding OPERATOR({schema}.<=>) %s::{schema}.vector) AS similarity
          FROM visual_learning_objects v
          JOIN LATERAL (SELECT external_url FROM visual_assets
                         WHERE vlo_id = v.id AND status <> 'blocked' AND external_url IS NOT NULL
                         ORDER BY created_at DESC LIMIT 1) a ON true
         WHERE v.status = 'active' AND v.brief_embedding IS NOT NULL
           AND v.modality = ANY(%s) AND v.grade_band = ANY(%s)
           AND (v.qa_verdict IS NULL OR v.qa_verdict IN ('auto_approved', 'approved'))
         ORDER BY v.brief_embedding OPERATOR({schema}.<=>) %s::{schema}.vector
         LIMIT %s
    """
    literal = _vector_literal(vector)
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (literal, list(IMAGE_MODALITIES), compatible_bands(grade_band), literal, limit))
            rows = [dict(r) for r in cur.fetchall()]
    return [r for r in rows if float(r["similarity"]) >= min_similarity]


async def verify_own_asset(candidate: dict, brief: str, grade_band: str) -> bool:
    """The vision check (EVE QA gate) of an existing image against the NEW
    brief. Costs one cheap vision call instead of a retrieval or generation.
    Any failure or outage means no reuse."""
    from app.services import eve_qa_service

    kind = "generated" if candidate["modality"] == "generated_image" else "retrieved"
    gate = await eve_qa_service.vision_gate(
        kind, candidate["asset_url"], brief, grade_band, governor.get_budget_config(),
        minor=grade_band in MINOR_BANDS,
    )
    return gate.passed


def store_embedding(vlo_id: str, vector: list[float]) -> None:
    try:
        schema = _vector_schema()
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"UPDATE visual_learning_objects SET brief_embedding = %s::{schema}.vector WHERE id = %s",
                    (_vector_literal(vector), vlo_id),
                )
    except Exception:
        logger.warning("eve: storing brief embedding failed", exc_info=True)


# ── Tier-share report ────────────────────────────────────────────────────────

def routing_stats(days: int = 30) -> dict:
    from app.services.visual_router_service import tier_of

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT selected_strategy AS strategy, execution_status AS status, count(*) AS n
                  FROM visual_plans
                 WHERE updated_at >= now() - make_interval(days => %s)
                 GROUP BY 1, 2
                """,
                (days,),
            )
            rows = [dict(r) for r in cur.fetchall()]
    by_strategy: dict[str, int] = {}
    by_tier: dict[str, int] = {}
    served = 0
    for r in rows:
        n = int(r["n"])
        by_strategy[r["strategy"] or "NONE"] = by_strategy.get(r["strategy"] or "NONE", 0) + n
        tier = tier_of(r["strategy"])
        if tier and r["status"] in ("ready", "queued"):
            by_tier[tier] = by_tier.get(tier, 0) + n
            served += n
    low = by_tier.get("T0", 0) + by_tier.get("T1", 0)
    return {
        "days": days,
        "plans": sum(by_strategy.values()),
        "by_strategy": by_strategy,
        "served_by_tier": by_tier,
        "served": served,
        "t0_t1_share_pct": round(100.0 * low / served, 1) if served else None,
    }
