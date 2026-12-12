import json
import logging
import uuid
import openai as _openai
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, BackgroundTasks, HTTPException, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from typing import Literal, Optional
from app.services.language_service import use_language, user_language
from app.models.schemas import Journey, JourneyStep, JourneysResponse, JourneyWithProgress, StepContentResponse, ExploreResponse
from app.models.visual_schemas import StepVisualResponse, VisualEvent, VisualEventRequest
from app.services.visual_registry_service import get_step_visual as get_step_visual_row
from app.services.visual_telemetry_service import record_event as record_visual_event
from app.services.child_features import allowed_age_groups, ensure_feature_allowed, ensure_journey_age_ok
from app.core.auth import get_optional_user, get_required_user, get_optional_acting_uid, get_acting_uid, get_active_acting_uid
from app.core.database import get_db
from app.core.limiter import limiter
from app.services.ai_service import (
    CONTENT_PROMPT_VERSION,
    _anchor_facts,
    _covered_block,
    generate_step_content,
    generate_journey,
    upsert_step_content,
)
from app.services.subscription_service import check_budget, record_usage
from app.services.provider_service import get_config
from app.services.image_service import generate_and_attach_hero
from app.services.suggestion_service import generate_next_level, pick_suggestions
from app.services.interest_profile_service import get_interest_profile, invalidate as invalidate_profile
from app.services.journey_access import (
    assert_can_read_journey,
    journey_not_found,
    journey_school_id,
    student_assigned_journey_ids,
)
from app.core.school_auth import is_school_student_uid

router = APIRouter()
logger = logging.getLogger(__name__)

# ── Curated journeys ──────────────────────────────────────────────────────────

SAMPLE_JOURNEYS: list[Journey] = [
    Journey(
        id="journey-dna",
        question="How does DNA work?",
        title="The Code of Life: DNA Decoded",
        description="From double helix to protein factories — unlock the molecular language that makes you, you.",
        age_group="all", difficulty="beginner", estimated_hours=3.0, icon="🧬",
        hero_image_url="https://jfgofptxwydthyompcqb.supabase.co/storage/v1/object/public/journey-images/journey-dna.webp",
        tags=["biology", "genetics", "molecules"],
        steps=[
            JourneyStep(id="dna-1", title="What is DNA?", description="Discover the molecule that holds the blueprint for all life on Earth", type="concept", estimated_minutes=15),
            JourneyStep(id="dna-2", title="The Double Helix", description="Explore the elegant twisted-ladder structure Watson and Crick revealed", type="concept", estimated_minutes=20),
            JourneyStep(id="dna-3", title="The Four Bases: A, T, G, C", description="Meet the alphabet of life — four chemical letters that write every living thing", type="concept", estimated_minutes=15),
            JourneyStep(id="dna-4", title="Reading the Code", description="How cells translate DNA sequences into the proteins that run your body", type="concept", estimated_minutes=25),
            JourneyStep(id="dna-5", title="DNA Replication", description="How your cells copy 3 billion base pairs every single time they divide", type="practice", estimated_minutes=20),
            JourneyStep(id="dna-6", title="Mutations & Evolution", description="How tiny copying errors drive the diversity of all life across billions of years", type="explore", estimated_minutes=20),
            JourneyStep(id="dna-7", title="CRISPR: Editing the Code", description="The revolutionary tool that lets scientists rewrite DNA like a text document", type="explore", estimated_minutes=25),
        ],
    ),
    Journey(
        id="journey-ml",
        question="How does machine learning work?",
        title="How Machines Actually Learn",
        description="Strip away the hype — understand the math, patterns, and intuition behind AI with zero jargon.",
        age_group="adults", difficulty="intermediate", estimated_hours=4.0, icon="🤖",
        hero_image_url="https://jfgofptxwydthyompcqb.supabase.co/storage/v1/object/public/journey-images/journey-ml.webp",
        tags=["AI", "math", "technology"],
        steps=[
            JourneyStep(id="ml-1", title="What is learning, really?", description="Before machines can learn, we need to understand what learning actually means", type="concept", estimated_minutes=15),
            JourneyStep(id="ml-2", title="Data: The Fuel of AI", description="Why garbage in means garbage out — the critical role of training data", type="concept", estimated_minutes=20),
            JourneyStep(id="ml-3", title="Linear Regression", description="The simplest learning algorithm: finding the line that fits the data", type="practice", estimated_minutes=25),
            JourneyStep(id="ml-4", title="Neural Networks from Scratch", description="How layers of simple math can learn to recognize cats, voices, and faces", type="concept", estimated_minutes=30),
            JourneyStep(id="ml-5", title="Training & Gradient Descent", description="The algorithm that nudges a model toward correctness, step by step", type="concept", estimated_minutes=25),
            JourneyStep(id="ml-6", title="Overfitting & Generalization", description="The classic trap — when a model memorizes instead of understanding", type="challenge", estimated_minutes=20),
            JourneyStep(id="ml-7", title="Build a Classifier", description="Apply everything: train a model to classify real data in your browser", type="practice", estimated_minutes=35),
            JourneyStep(id="ml-8", title="Where AI Breaks", description="Bias, hallucinations, and why AI fails — the limits you need to know", type="explore", estimated_minutes=20),
        ],
    ),
    Journey(
        id="journey-rockets",
        question="How do rockets work?",
        title="From Gunpowder to Orbit",
        description="Newton's laws meet engineering to explain how humans punch through Earth's gravity.",
        age_group="all", difficulty="beginner", estimated_hours=2.5, icon="🚀",
        hero_image_url="https://jfgofptxwydthyompcqb.supabase.co/storage/v1/object/public/journey-images/journey-rockets.webp",
        tags=["physics", "engineering", "space"],
        steps=[
            JourneyStep(id="r-1", title="Newton's Third Law", description="Every action has an equal and opposite reaction — the engine of rocketry", type="concept", estimated_minutes=15),
            JourneyStep(id="r-2", title="What is Thrust?", description="How controlled explosions push 500 tons of metal into the sky", type="concept", estimated_minutes=15),
            JourneyStep(id="r-3", title="The Tyranny of the Rocket Equation", description="Why rockets are mostly fuel — the brutal math of getting to orbit", type="concept", estimated_minutes=20),
            JourneyStep(id="r-4", title="Staging: Dropping Dead Weight", description="The clever trick that makes orbital rockets actually possible", type="concept", estimated_minutes=15),
            JourneyStep(id="r-5", title="Orbital Mechanics 101", description="Why you don't fly to space — you fall sideways fast enough to miss the Earth", type="concept", estimated_minutes=20),
            JourneyStep(id="r-6", title="Reusable Rockets", description="How SpaceX and others changed the economics of spaceflight forever", type="explore", estimated_minutes=20),
            JourneyStep(id="r-7", title="Design Your Own Mission", description="Apply the rocket equation to plan a mission to the Moon", type="challenge", estimated_minutes=25),
        ],
    ),
    Journey(
        id="journey-music",
        question="How does music theory work?",
        title="Music Theory Without the Boring Parts",
        description="Why do minor chords feel sad? Why does a melody feel unresolved? Discover the physics of beauty.",
        age_group="all", difficulty="beginner", estimated_hours=3.0, icon="🎵",
        hero_image_url="https://jfgofptxwydthyompcqb.supabase.co/storage/v1/object/public/journey-images/journey-music.webp",
        tags=["music", "creativity", "acoustics"],
        steps=[
            JourneyStep(id="m-1", title="What is Sound?", description="Vibrations, frequencies, and why your ear tells a story from air waves", type="concept", estimated_minutes=15),
            JourneyStep(id="m-2", title="The Chromatic Scale", description="The 12 notes that underpin all Western music — and why those 12?", type="concept", estimated_minutes=20),
            JourneyStep(id="m-3", title="Intervals & Tension", description="Why some note pairs feel consonant and others demand resolution", type="concept", estimated_minutes=20),
            JourneyStep(id="m-4", title="Building Chords", description="Stack thirds and you get majors, minors, 7ths — learn the recipe", type="practice", estimated_minutes=25),
            JourneyStep(id="m-5", title="Scales & Keys", description="The selection of notes that gives a piece its emotional home", type="practice", estimated_minutes=20),
            JourneyStep(id="m-6", title="Chord Progressions", description="The IV-V-I resolution that lives in thousands of songs you know", type="explore", estimated_minutes=25),
        ],
    ),
    Journey(
        id="journey-climate",
        question="Why does climate change happen?",
        title="Why Does Climate Change?",
        description="Atmospheric physics, feedback loops, and what the data says — no politics, just the science.",
        age_group="adults", difficulty="intermediate", estimated_hours=3.5, icon="🌍",
        hero_image_url="https://jfgofptxwydthyompcqb.supabase.co/storage/v1/object/public/journey-images/journey-climate.webp",
        tags=["climate", "science", "environment"],
        steps=[
            JourneyStep(id="c-1", title="The Greenhouse Effect", description="How certain gases trap heat like a blanket around the planet", type="concept", estimated_minutes=20),
            JourneyStep(id="c-2", title="Carbon Dioxide & Methane", description="Why these two molecules punch so far above their weight", type="concept", estimated_minutes=20),
            JourneyStep(id="c-3", title="Reading the Ice Cores", description="800,000 years of climate history locked in Antarctic ice", type="explore", estimated_minutes=20),
            JourneyStep(id="c-4", title="Feedback Loops", description="Melting ice reduces reflectivity, which melts more ice — runaway dynamics explained", type="concept", estimated_minutes=25),
            JourneyStep(id="c-5", title="The Data So Far", description="What global temperature records actually show — the undisputed facts", type="practice", estimated_minutes=20),
            JourneyStep(id="c-6", title="Tipping Points", description="The thresholds scientists worry about — and what crossing them means", type="concept", estimated_minutes=25),
            JourneyStep(id="c-7", title="Solutions Landscape", description="From carbon capture to solar — what the options are and their trade-offs", type="explore", estimated_minutes=20),
        ],
    ),
    Journey(
        id="journey-finance",
        question="How does personal finance work?",
        title="Money: How It Actually Works",
        description="Interest, inflation, and investing — the financial literacy school never taught you.",
        age_group="adults", difficulty="beginner", estimated_hours=2.0, icon="💰",
        hero_image_url="https://jfgofptxwydthyompcqb.supabase.co/storage/v1/object/public/journey-images/journey-finance.webp",
        tags=["finance", "investing", "life skills"],
        steps=[
            JourneyStep(id="f-1", title="What is Money, Actually?", description="Beyond paper and coins — money as trust, debt, and collective agreement", type="concept", estimated_minutes=15),
            JourneyStep(id="f-2", title="The Time Value of Money", description="Why a dollar today is worth more than a dollar tomorrow", type="concept", estimated_minutes=20),
            JourneyStep(id="f-3", title="Compound Interest", description="Einstein's 'eighth wonder' — the math that makes wealth grow (or debt explode)", type="practice", estimated_minutes=20),
            JourneyStep(id="f-4", title="Inflation & Purchasing Power", description="Why saving cash under a mattress is a guaranteed loss", type="concept", estimated_minutes=15),
            JourneyStep(id="f-5", title="Investing 101", description="Stocks, bonds, index funds — what they are and why diversification matters", type="concept", estimated_minutes=20),
            JourneyStep(id="f-6", title="Build Your First Budget", description="The 50/30/20 rule and how to make it work for your actual life", type="challenge", estimated_minutes=25),
        ],
    ),
]

_journey_map = {j.id: j for j in SAMPLE_JOURNEYS}


def _row_to_journey(row: dict, viewer_uid: Optional[str] = None) -> Journey:
    steps_data = row.get("steps") or []
    if isinstance(steps_data, str):
        steps_data = json.loads(steps_data)
    steps = [JourneyStep(**s) for s in steps_data]
    tags = row.get("tags") or []
    return Journey(
        id=row["id"],
        question=row["question"],
        title=row["title"],
        description=row["description"],
        age_group=row.get("age_group", "all"),
        difficulty=row.get("difficulty", "beginner"),
        estimated_hours=row["estimated_hours"],
        steps=steps,
        tags=tags if isinstance(tags, list) else list(tags),
        icon=row.get("icon", "🎯"),
        hero_image_url=row.get("hero_image_url"),
        language=row.get("language") or "en",
        created_at=str(row.get("created_at", "")),
        marketplace_status=row.get("marketplace_status", "private"),
        popularity_score=float(row.get("popularity_score") or 0),
        like_count=int(row.get("like_count") or 0),
        forked_from_id=row.get("forked_from_id"),
        is_owner=bool(viewer_uid and row.get("uid") == viewer_uid),
    )


def _invalidate_recommendation_cache(uid: str) -> None:
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM journey_recommendations WHERE uid = %s", (uid,))
    except Exception:
        logger.debug("journeys: recommendation cache invalidation failed (non-fatal)")


def _db_journey(journey_id: str, viewer_uid: Optional[str] = None) -> Optional[Journey]:
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM journeys WHERE id = %s", (journey_id,))
                row = cur.fetchone()
                return _row_to_journey(dict(row), viewer_uid) if row else None
    except Exception:
        return None


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("", response_model=JourneysResponse, summary="List all journeys")
def list_journeys(response: Response, uid: Optional[str] = Depends(get_optional_acting_uid)):
    user_journeys: list[Journey] = []
    in_progress: list[JourneyWithProgress] = []
    if is_school_student_uid(uid):
        return _student_journeys(response, uid)

    if uid:
        response.headers["Cache-Control"] = "private, max-age=0"
        try:
            with get_db() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT * FROM journeys
                        WHERE uid = %s AND is_curated = FALSE AND school_id IS NULL
                        ORDER BY created_at DESC
                        """,
                        (uid,),
                    )
                    rows = cur.fetchall()
                    user_journeys = [_row_to_journey(dict(r), uid) for r in rows]

                    # Fetch per-journey step completion counts for this user.
                    cur.execute(
                        """
                        SELECT journey_id,
                               COUNT(DISTINCT step_id) AS steps_done,
                               MAX(completed_at)::text  AS last_active_at
                        FROM user_progress
                        WHERE uid = %s
                        GROUP BY journey_id
                        """,
                        (uid,),
                    )
                    progress_rows = {r["journey_id"]: r for r in cur.fetchall()}
        except Exception:
            progress_rows = {}

        # Build in-progress list: started (steps_done > 0) but not finished.
        all_candidate_journeys = user_journeys + list(SAMPLE_JOURNEYS)
        for j in all_candidate_journeys:
            p = progress_rows.get(j.id)
            if not p:
                continue
            steps_done = int(p["steps_done"])
            total = len(j.steps)
            if steps_done > 0 and steps_done < total:
                in_progress.append(
                    JourneyWithProgress(
                        **j.model_dump(),
                        steps_done=steps_done,
                        last_active_at=p.get("last_active_at"),
                    )
                )
        # Most recently active first.
        in_progress.sort(key=lambda x: x.last_active_at or "", reverse=True)
    else:
        response.headers["Cache-Control"] = "public, max-age=60, s-maxage=300"

    all_journeys = user_journeys + SAMPLE_JOURNEYS
    return JourneysResponse(journeys=all_journeys, in_progress=in_progress, total=len(all_journeys))


def _student_journeys(response: Response, uid: str) -> JourneysResponse:
    """A school student sees only the published courses assigned to their
    active classes — no curated or community journeys (decision D5)."""
    response.headers["Cache-Control"] = "private, max-age=0"
    journey_ids = student_assigned_journey_ids(uid)
    journeys: list[Journey] = []
    in_progress: list[JourneyWithProgress] = []
    if journey_ids:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM journeys WHERE id = ANY(%s) ORDER BY title",
                    (journey_ids,),
                )
                journeys = [_row_to_journey(dict(r)) for r in cur.fetchall()]
                cur.execute(
                    """
                    SELECT journey_id, COUNT(DISTINCT step_id) AS steps_done,
                           MAX(completed_at)::text AS last_active_at
                      FROM user_progress
                     WHERE uid = %s AND journey_id = ANY(%s)
                     GROUP BY journey_id
                    """,
                    (uid, journey_ids),
                )
                progress_rows = {r["journey_id"]: r for r in cur.fetchall()}
        for j in journeys:
            p = progress_rows.get(j.id)
            if p and 0 < int(p["steps_done"]) < len(j.steps):
                in_progress.append(JourneyWithProgress(
                    **j.model_dump(), steps_done=int(p["steps_done"]),
                    last_active_at=p.get("last_active_at"),
                ))
        in_progress.sort(key=lambda x: x.last_active_at or "", reverse=True)
    return JourneysResponse(journeys=journeys, in_progress=in_progress, total=len(journeys))


_RECOMMENDATION_TTL_HOURS = 24
_REASON_TEMPLATES = {
    "interest":        "Based on your interest in {topic}",
    "declared":        "You said you're interested in {topic}",
    "mastery_gap":     "Strengthen your understanding of {topic}",
    "level_up":        "Ready for the next level in {topic}?",
    "quiz_struggle":   "Solidify your knowledge of {topic}",
}


class RecommendationItem(BaseModel):
    journey: Journey
    reason: str
    reason_type: str


class RecommendationsResponse(BaseModel):
    recommendations: list[RecommendationItem] = []
    cached: bool = False
    generated_at: Optional[str] = None


def _score_journey(j: Journey, profile, preferred_difficulty: str, curated_ids: set[str]) -> float:
    from app.services.interest_profile_service import TopicSignal
    score = 0.0
    j_tags = {t.lower() for t in j.tags}
    for sig in profile.top_topics[:5]:
        if sig.topic in j_tags:
            score += sig.weight * 0.5
    if j.difficulty == preferred_difficulty:
        score += 0.2
    if j.id in curated_ids:
        score += 0.1
    return score


def _reason_for(j: Journey, profile) -> tuple[str, str]:
    """Return (reason_text, reason_type) for a recommended journey."""
    j_tags = {t.lower() for t in j.tags}
    for sig in profile.top_topics:
        if sig.topic in j_tags:
            template = _REASON_TEMPLATES.get(sig.signal_type, _REASON_TEMPLATES["interest"])
            return template.format(topic=sig.topic), sig.signal_type
    return "Picked for you", "interest"


@router.get("/recommendations", response_model=RecommendationsResponse, summary="Personalised journey recommendations")
async def journey_recommendations(background_tasks: BackgroundTasks, ctx: tuple = Depends(get_active_acting_uid)):
    """
    Returns up to 6 journey recommendations ranked by the user's interest profile.
    Cached for 24 hours per user; cache is invalidated on new explore calls or
    journey step completions. A child profile only gets journeys inside its age band.
    """
    uid, _ = ctx
    band = allowed_age_groups(uid)  # None = no restriction
    # ── Check DB cache ────────────────────────────────────────────────────────
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT journeys, generated_at FROM journey_recommendations WHERE uid = %s AND expires_at > NOW()",
                    (uid,),
                )
                cached_row = cur.fetchone()
                if cached_row:
                    raw = cached_row["journeys"]
                    if isinstance(raw, str):
                        raw = json.loads(raw)
                    recs = []
                    for item in raw:
                        try:
                            if band is not None and (item["journey"].get("age_group") or "all") not in band:
                                continue
                            recs.append(RecommendationItem(
                                journey=Journey(**item["journey"]),
                                reason=item["reason"],
                                reason_type=item["reason_type"],
                            ))
                        except Exception:
                            continue
                    return RecommendationsResponse(
                        recommendations=recs,
                        cached=True,
                        generated_at=str(cached_row["generated_at"]),
                    )
    except Exception:
        logger.exception("recommendations: cache read failed")

    # ── Build interest profile ────────────────────────────────────────────────
    profile = await get_interest_profile(uid)

    # ── Candidate pool ────────────────────────────────────────────────────────
    pool: list[Journey] = list(SAMPLE_JOURNEYS)
    started_ids: set[str] = set()
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM journeys WHERE (uid != %s OR uid IS NULL) AND school_id IS NULL",
                    (uid,),
                )
                for r in cur.fetchall():
                    try:
                        pool.append(_row_to_journey(dict(r)))
                    except Exception:
                        continue

                cur.execute(
                    "SELECT DISTINCT journey_id FROM user_progress WHERE uid = %s",
                    (uid,),
                )
                started_ids = {r["journey_id"] for r in cur.fetchall()}
    except Exception:
        logger.exception("recommendations: failed to load pool / progress")

    curated_ids = set(_journey_map.keys())

    # ── Score and filter ──────────────────────────────────────────────────────
    candidates = [
        j for j in pool
        if j.id not in started_ids
        and (band is None or (j.age_group or "all") in band)
    ]
    # Deduplicate by id
    seen_ids: set[str] = set()
    unique_candidates: list[Journey] = []
    for j in candidates:
        if j.id not in seen_ids:
            seen_ids.add(j.id)
            unique_candidates.append(j)

    scored = [
        (j, _score_journey(j, profile, profile.preferred_difficulty, curated_ids))
        for j in unique_candidates
    ]
    scored.sort(key=lambda x: -x[1])

    strong_matches = [(j, s) for j, s in scored if s >= 0.3]
    recommendations: list[RecommendationItem] = []

    for j, _ in strong_matches[:6]:
        reason, reason_type = _reason_for(j, profile)
        recommendations.append(RecommendationItem(journey=j, reason=reason, reason_type=reason_type))

    # ── AI gap-fill if fewer than 3 strong matches ────────────────────────────
    if len(recommendations) < 3 and profile.top_topics:
        gap_topics = [
            sig for sig in profile.top_topics
            if not any(sig.topic in {t.lower() for t in rec.journey.tags} for rec in recommendations)
        ][:2]

        for sig in gap_topics:
            if len(recommendations) >= 6:
                break
            allowed, _ = check_budget(uid)
            if not allowed:
                break
            try:
                question_map = {
                    "quiz_struggle": f"Create a clear reinforcement journey on {sig.topic} for a learner who is struggling with it",
                    "mastery_gap":   f"Teach {sig.topic} to someone who has started learning it but needs to build deeper understanding",
                    "level_up":      f"What are the advanced aspects of {sig.topic} for someone who already knows the basics?",
                }
                question = question_map.get(sig.signal_type, f"How does {sig.topic} work?")
                journey, in_tok, out_tok = await generate_journey(
                    question=question,
                    age_group=profile.age_group,
                    uid=uid,
                    language=user_language(uid),
                )
                record_usage(uid, in_tok, out_tok, get_config("journey")["model"], interaction_type="journey")
                try:
                    with get_db() as conn:
                        with conn.cursor() as cur:
                            cur.execute(
                                """
                                INSERT INTO journeys
                                    (id, uid, question, title, description, age_group, difficulty,
                                     estimated_hours, steps, tags, icon, is_curated)
                                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, FALSE)
                                ON CONFLICT (id) DO NOTHING
                                """,
                                (
                                    journey.id, uid, journey.question, journey.title,
                                    journey.description, journey.age_group, journey.difficulty,
                                    journey.estimated_hours,
                                    json.dumps([s.model_dump() for s in journey.steps]),
                                    journey.tags, journey.icon,
                                ),
                            )
                            if journey.language != "en":
                                cur.execute("UPDATE journeys SET language = %s WHERE id = %s",
                                            (journey.language, journey.id))
                except Exception:
                    logger.exception("recommendations: failed to persist gap-fill journey")
                background_tasks.add_task(generate_and_attach_hero, journey, uid)
                template = _REASON_TEMPLATES.get(sig.signal_type, _REASON_TEMPLATES["interest"])
                recommendations.append(RecommendationItem(
                    journey=journey,
                    reason=template.format(topic=sig.topic),
                    reason_type=sig.signal_type,
                ))
            except Exception:
                logger.exception("recommendations: gap-fill generation failed for topic %s", sig.topic)

    # ── Persist to cache ──────────────────────────────────────────────────────
    if recommendations:
        cache_payload = json.dumps([
            {"journey": r.journey.model_dump(), "reason": r.reason, "reason_type": r.reason_type}
            for r in recommendations
        ])
        expires_at = datetime.now(timezone.utc) + timedelta(hours=_RECOMMENDATION_TTL_HOURS)
        try:
            with get_db() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO journey_recommendations (uid, journeys, expires_at)
                        VALUES (%s, %s::jsonb, %s)
                        ON CONFLICT (uid) DO UPDATE
                            SET journeys = EXCLUDED.journeys,
                                generated_at = now(),
                                expires_at = EXCLUDED.expires_at
                        """,
                        (uid, cache_payload, expires_at),
                    )
        except Exception:
            logger.exception("recommendations: failed to write cache")

    return RecommendationsResponse(
        recommendations=recommendations,
        cached=False,
        generated_at=datetime.now(timezone.utc).isoformat(),
    )


_MARKETPLACE_SORTS = {  # fixed fragments only: the sort key is never interpolated from the request
    "popular": "popularity_score DESC, created_at DESC",
    "new": "created_at DESC",
    "liked": "like_count DESC, popularity_score DESC, created_at DESC",
}


def _search_terms(q: Optional[str]) -> list[str]:
    """Up to 5 words, LIKE wildcards escaped, so '100%' or 'a_b' match literally."""
    words = [w[:50] for w in (q or "").split() if w][:5]
    return [w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for w in words]


_MARKETPLACE_DEFAULT_LIMIT = 20
_MARKETPLACE_MAX_LIMIT = 50


class MarketplaceResponse(BaseModel):
    journeys: list[Journey] = []
    total: int
    limit: int
    offset: int


@router.get(
    "/marketplace",
    response_model=MarketplaceResponse,
    summary="Browse published, community-popular journeys",
)
def marketplace_journeys(
    response: Response,
    age_group: Optional[str] = None,
    difficulty: Optional[str] = None,
    tag: Optional[str] = None,
    q: Optional[str] = Query(None, max_length=100, description="Words that must each appear in the title, description or a tag"),
    sort: str = Query("popular", pattern="^(popular|new|liked)$"),
    limit: int = Query(_MARKETPLACE_DEFAULT_LIMIT, ge=1, le=_MARKETPLACE_MAX_LIMIT),
    offset: int = Query(0, ge=0),
    uid: Optional[str] = Depends(get_optional_acting_uid),
):
    """Journeys are surfaced here automatically once a scheduled job flags them as
    popular (unique learners / likes) and an admin approves them — see
    `_marketplace_popularity_scan` and `/admin/marketplace-queue`."""
    ensure_feature_allowed(uid, "marketplace")
    # The list depends on who is asking (own journeys are left out, a child profile
    # sees only its age band), so it must never sit in a shared cache for a
    # signed-in caller.
    response.headers["Cache-Control"] = (
        "private, max-age=60" if uid else "public, max-age=60, s-maxage=300"
    )

    filters = ["marketplace_status = 'published'", "school_id IS NULL"]
    params: list = []
    if uid:
        filters.append("uid IS DISTINCT FROM %s")
        params.append(uid)
    band = allowed_age_groups(uid)
    if band is not None:
        # A child profile's band wins over whatever age_group the client asks for.
        filters.append("age_group = ANY(%s)")
        params.append(band)
        if age_group and age_group not in band:
            age_group = None
    if age_group:
        filters.append("age_group = %s")
        params.append(age_group)
    if difficulty:
        filters.append("difficulty = %s")
        params.append(difficulty)
    if tag:
        filters.append("%s = ANY(tags)")
        params.append(tag)
    for term in _search_terms(q):
        pattern = f"%{term}%"
        filters.append("(title ILIKE %s ESCAPE '\\' OR description ILIKE %s ESCAPE '\\' "
                       "OR EXISTS (SELECT 1 FROM unnest(tags) t WHERE t ILIKE %s ESCAPE '\\'))")
        params.extend([pattern, pattern, pattern])
    where_clause = " AND ".join(filters)
    order_by = _MARKETPLACE_SORTS[sort]

    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) AS n FROM journeys WHERE {where_clause}", params)
                total = int(cur.fetchone()["n"])
                cur.execute(
                    f"""
                    SELECT * FROM journeys
                    WHERE {where_clause}
                    ORDER BY {order_by}
                    LIMIT %s OFFSET %s
                    """,
                    params + [limit, offset],
                )
                journeys = [_row_to_journey(dict(r)) for r in cur.fetchall()]
    except Exception:
        logger.exception("marketplace: listing query failed")
        raise HTTPException(status_code=500, detail="Failed to load marketplace")

    return MarketplaceResponse(journeys=journeys, total=total, limit=limit, offset=offset)


class LikeResponse(BaseModel):
    liked: bool
    like_count: int


@router.post(
    "/{journey_id}/like",
    response_model=LikeResponse,
    summary="Toggle a like on a journey (feeds the marketplace popularity score)",
)
def toggle_journey_like(journey_id: str, ctx: tuple = Depends(get_active_acting_uid)):
    uid, _ = ctx
    # Likes feed the marketplace; school courses never enter it (D11). The
    # school check runs first so a school course is a plain 404 for everyone.
    if assert_can_read_journey(uid, journey_id):
        raise journey_not_found()
    ensure_feature_allowed(uid, "marketplace")
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM journeys WHERE id = %s", (journey_id,))
                if not cur.fetchone():
                    raise HTTPException(status_code=404, detail="Journey not found")

                cur.execute(
                    "DELETE FROM journey_likes WHERE uid = %s AND journey_id = %s",
                    (uid, journey_id),
                )
                if cur.rowcount:
                    liked = False
                    cur.execute(
                        "UPDATE journeys SET like_count = GREATEST(like_count - 1, 0) "
                        "WHERE id = %s RETURNING like_count",
                        (journey_id,),
                    )
                else:
                    cur.execute(
                        "INSERT INTO journey_likes (uid, journey_id) VALUES (%s, %s)",
                        (uid, journey_id),
                    )
                    liked = True
                    cur.execute(
                        "UPDATE journeys SET like_count = like_count + 1 "
                        "WHERE id = %s RETURNING like_count",
                        (journey_id,),
                    )
                like_count = int(cur.fetchone()["like_count"])
    except HTTPException:
        raise
    except Exception:
        logger.exception("failed to toggle journey like")
        raise HTTPException(status_code=500, detail="Failed to update like")

    return LikeResponse(liked=liked, like_count=like_count)


@router.post(
    "/{journey_id}/fork",
    response_model=ExploreResponse,
    summary="Fork a published marketplace journey into your own journeys",
)
def fork_journey(journey_id: str, ctx: tuple = Depends(get_active_acting_uid)):
    """Mirrors POST /explore/confirm: persists an independent copy owned by the
    forking user. The fork starts private again — it earns its own place in the
    marketplace rather than inheriting the source's popularity/approval."""
    uid, _ = ctx
    if assert_can_read_journey(uid, journey_id):
        raise journey_not_found()
    ensure_feature_allowed(uid, "marketplace")
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM journeys WHERE id = %s AND marketplace_status = 'published' "
                    "AND school_id IS NULL",
                    (journey_id,),
                )
                row = cur.fetchone()
    except Exception:
        logger.exception("fork: source lookup failed")
        raise HTTPException(status_code=500, detail="Fork failed")

    if not row:
        raise HTTPException(status_code=404, detail="Marketplace journey not found")
    groups = allowed_age_groups(uid)
    if groups is not None and (row["age_group"] or "all") not in groups:
        raise HTTPException(status_code=404, detail="Marketplace journey not found")

    source = dict(row)
    new_id = str(uuid.uuid4())
    steps_json = source["steps"] if isinstance(source["steps"], str) else json.dumps(source["steps"])

    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO journeys
                        (id, uid, question, title, description, age_group, difficulty,
                         estimated_hours, steps, tags, icon, is_curated,
                         learner_purpose, topic_expertise, hero_image_url, forked_from_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, FALSE, %s, %s, %s, %s)
                    """,
                    (
                        new_id, uid, source["question"], source["title"], source["description"],
                        source["age_group"], source["difficulty"], source["estimated_hours"],
                        steps_json, source.get("tags") or [], source.get("icon", "🎯"),
                        source.get("learner_purpose"), source.get("topic_expertise"),
                        source.get("hero_image_url"), journey_id,
                    ),
                )
                if (source.get("language") or "en") != "en":
                    cur.execute("UPDATE journeys SET language = %s WHERE id = %s", (source["language"], new_id))
                # Copy cached step content so the fork doesn't need to re-warm via AI.
                cur.execute(
                    """
                    INSERT INTO step_content (journey_id, step_id, content, quiz_anchors, model, prompt_version, image_url)
                    SELECT %s, step_id, content, quiz_anchors, model, prompt_version, image_url
                    FROM step_content WHERE journey_id = %s
                    """,
                    (new_id, journey_id),
                )
    except Exception:
        logger.exception("fork: failed to persist forked journey")
        raise HTTPException(status_code=500, detail="Failed to fork journey")

    invalidate_profile(uid)
    _invalidate_recommendation_cache(uid)

    forked = _db_journey(new_id, uid)
    if not forked:
        raise HTTPException(status_code=500, detail="Fork saved but could not be reloaded")
    return ExploreResponse(journey=forked)


class SubmitToMarketplaceResponse(BaseModel):
    marketplace_status: str


@router.post(
    "/{journey_id}/submit-to-marketplace",
    response_model=SubmitToMarketplaceResponse,
    summary="Creator opt-in: ask for this journey to be reviewed for the marketplace",
)
def submit_to_marketplace(journey_id: str, ctx: tuple = Depends(get_active_acting_uid)):
    """Puts the caller's own journey into the admin review queue immediately,
    without waiting for the popularity job. Still requires admin approval
    before it's publicly listed — this only requests review, it never
    publishes directly. A no-op if already pending/published."""
    uid, _ = ctx
    if assert_can_read_journey(uid, journey_id):
        raise journey_not_found()
    if uid.startswith("prof_"):
        # A child profile's journeys never go public; the marketplace is adults' to fill.
        raise HTTPException(status_code=403, detail={
            "error": "feature_disabled", "feature": "marketplace",
            "message": "Child profiles can't share journeys publicly.",
        })
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT uid, marketplace_status FROM journeys WHERE id = %s",
                    (journey_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Journey not found")
                if row["uid"] != uid:
                    raise HTTPException(status_code=403, detail="You can only submit your own journeys")
                if row["marketplace_status"] in ("pending_review", "published"):
                    return SubmitToMarketplaceResponse(marketplace_status=row["marketplace_status"])

                cur.execute(
                    """
                    UPDATE journeys SET marketplace_status = 'pending_review'
                    WHERE id = %s
                    RETURNING marketplace_status
                    """,
                    (journey_id,),
                )
                updated = cur.fetchone()
    except HTTPException:
        raise
    except Exception:
        logger.exception("failed to submit journey to marketplace")
        raise HTTPException(status_code=500, detail="Failed to submit")

    return SubmitToMarketplaceResponse(marketplace_status=updated["marketplace_status"])


@router.get("/{journey_id}", response_model=Journey, summary="Get a journey by ID")
def get_journey(journey_id: str, uid: Optional[str] = Depends(get_optional_user)):
    assert_can_read_journey(uid, journey_id)
    journey = _db_journey(journey_id, uid) or _journey_map.get(journey_id)
    if not journey:
        raise HTTPException(status_code=404, detail="Journey not found")
    ensure_journey_age_ok(uid, journey_id, journey.age_group)
    # A student opening an assigned course learns whether the tutor is on so the
    # UI can hide it rather than offer a tutor that 403s (SC-503).
    if is_school_student_uid(uid):
        from app.services.school_assignment_service import student_tutor_allowed
        journey.tutor_enabled = student_tutor_allowed(uid, journey_id)
    return journey


class SuggestionsResponse(BaseModel):
    next_level: Optional[Journey] = None
    similar: list[Journey] = []
    next_level_generated: bool = False
    resume: Optional[JourneyWithProgress] = None


@router.get(
    "/{journey_id}/suggestions",
    response_model=SuggestionsResponse,
    summary="Post-completion suggestions: next level + similar journeys, unique to the user",
)
async def journey_suggestions(journey_id: str, background_tasks: BackgroundTasks, ctx: tuple = Depends(get_active_acting_uid)):
    uid, _ = ctx
    assert_can_read_journey(uid, journey_id)
    source = _db_journey(journey_id) or _journey_map.get(journey_id)
    if not source:
        raise HTTPException(status_code=404, detail="Journey not found")

    # Candidate pool: every stored non-school journey + the curated catalogue.
    pool: list[Journey] = []
    authored_ids: set[str] = set()
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM journeys WHERE school_id IS NULL")
                for r in cur.fetchall():
                    row = dict(r)
                    try:
                        pool.append(_row_to_journey(row))
                    except Exception:
                        continue
                    if row.get("uid") == uid:
                        authored_ids.add(row["id"])
    except Exception:
        logger.exception("suggestions: failed to load journey pool")
    pool.extend(SAMPLE_JOURNEYS)

    # Progress: started_ids, in-progress journeys, and source completion state.
    started_ids: set[str] = set()
    source_steps_done = 0
    in_progress_journeys: list[JourneyWithProgress] = []
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT journey_id,
                           COUNT(DISTINCT step_id) AS done,
                           MAX(completed_at)::text  AS last_active_at
                    FROM user_progress WHERE uid = %s GROUP BY journey_id
                    """,
                    (uid,),
                )
                progress_map: dict[str, dict] = {}
                for r in cur.fetchall():
                    started_ids.add(r["journey_id"])
                    progress_map[r["journey_id"]] = dict(r)
                    if r["journey_id"] == journey_id:
                        source_steps_done = int(r["done"])

        # Build in-progress list from the full pool (exclude source journey).
        all_pool = pool + list(SAMPLE_JOURNEYS)
        seen_ip: set[str] = set()
        for j in all_pool:
            if j.id in seen_ip or j.id == journey_id:
                continue
            p = progress_map.get(j.id)
            if not p:
                continue
            steps_done = int(p["done"])
            if 0 < steps_done < len(j.steps):
                in_progress_journeys.append(
                    JourneyWithProgress(
                        **j.model_dump(),
                        steps_done=steps_done,
                        last_active_at=p.get("last_active_at"),
                    )
                )
                seen_ip.add(j.id)
    except Exception:
        logger.exception("suggestions: failed to load user progress")

    source_completed = len(source.steps) > 0 and source_steps_done >= len(source.steps)

    # Interest profile for weighted scoring (non-fatal if unavailable).
    try:
        profile = await get_interest_profile(uid)
    except Exception:
        profile = None

    next_level, similar, resume = pick_suggestions(
        source=source,
        pool=pool,
        started_ids=started_ids,
        authored_ids=authored_ids,
        curated_ids=set(_journey_map.keys()),
        interest_profile=profile,
        in_progress=in_progress_journeys,
    )

    generated = False
    if next_level is None and source_completed:
        next_level = await generate_next_level(uid, source)
        generated = next_level is not None
        if next_level is not None:
            background_tasks.add_task(generate_and_attach_hero, next_level, uid)

    return SuggestionsResponse(
        next_level=next_level,
        similar=similar,
        next_level_generated=generated,
        resume=resume,
    )


# ── Step content generation context helpers ──────────────────────────────────

def _journey_learner_context(journey_id: str) -> tuple[Optional[str], Optional[str]]:
    """Fetch (learner_purpose, topic_expertise) captured when the journey was created."""
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT learner_purpose, topic_expertise FROM journeys WHERE id = %s",
                    (journey_id,),
                )
                row = cur.fetchone()
                if row:
                    return row.get("learner_purpose"), row.get("topic_expertise")
    except Exception:
        logger.debug("learner context fetch failed for journey %s", journey_id)
    return None, None


def _step_generation_context(journey: Journey, step_id: str) -> tuple[list[str], tuple[int, int], str]:
    """Return (outline, position, covered-facts block from earlier cached steps)."""
    outline = [s.title for s in journey.steps]
    idx = next((i for i, s in enumerate(journey.steps) if s.id == step_id), 0)
    position = (idx + 1, len(journey.steps))

    covered: list[str] = []
    earlier_ids = [s.id for s in journey.steps[:idx]]
    if earlier_ids:
        try:
            with get_db() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT step_id, quiz_anchors FROM step_content "
                        "WHERE journey_id = %s AND step_id = ANY(%s)",
                        (journey.id, earlier_ids),
                    )
                    by_id = {r["step_id"]: r["quiz_anchors"] for r in cur.fetchall()}
            for sid in earlier_ids:
                if sid in by_id:
                    covered.extend(_anchor_facts(by_id[sid]))
        except Exception:
            logger.debug("covered-facts fetch failed for journey %s", journey.id)
    return outline, position, _covered_block(covered)


async def _generate_step_for_journey(
    journey: Journey,
    step: JourneyStep,
    uid: str,
    refinement_note: Optional[str] = None,
) -> tuple[str, list[dict], int, int]:
    learner_purpose, topic_expertise = _journey_learner_context(journey.id)
    outline, position, covered = _step_generation_context(journey, step.id)
    with use_language(journey.language):   # a lesson is written in its journey's language
        return await generate_step_content(
            step_title=step.title,
            step_description=step.description,
            step_type=step.type,
            journey_title=journey.title,
            journey_question=journey.question,
            age_group=journey.age_group,
            uid=uid,
            difficulty=journey.difficulty,
            learner_purpose=learner_purpose,
            topic_expertise=topic_expertise,
            journey_outline=outline,
            step_position=position,
            covered_facts=covered or None,
            core_question=step.core_question,
            seed_facts=step.seed_facts,
            refinement_note=refinement_note,
        )


async def _regenerate_step_task(
    journey_id: str,
    step_id: str,
    uid: str,
    refinement_note: Optional[str] = None,
) -> None:
    """Background: regenerate a cached step at current quality. Never raises.
    Never runs for a school course (its content is the teacher's publish)."""
    try:
        if journey_school_id(journey_id):
            return
        allowed, _ = check_budget(uid)
        if not allowed:
            return
        journey = _db_journey(journey_id) or _journey_map.get(journey_id)
        if not journey:
            return
        step = next((s for s in journey.steps if s.id == step_id), None)
        if not step:
            return
        content, quiz_anchors, in_tok, out_tok = await _generate_step_for_journey(
            journey, step, uid, refinement_note
        )
        model = get_config("step_content")["model"]
        upsert_step_content(journey_id, step_id, content, quiz_anchors, model, overwrite=True)
        record_usage(uid, in_tok, out_tok, model, interaction_type="step_content")
    except Exception:
        logger.warning("background step regeneration failed journey=%s step=%s",
                       journey_id, step_id, exc_info=True)


async def _illustrate_step_task(uid: str, journey_id: str, step_id: str, content: str) -> None:
    """Background: give a step its picture if it has none. Never raises."""
    from app.services.step_illustration_service import enabled, illustrate_step

    if not enabled():
        return
    try:
        journey = await run_in_threadpool(lambda: _db_journey(journey_id) or _journey_map.get(journey_id))
        step = next((s for s in journey.steps if s.id == step_id), None) if journey else None
        if step:
            await illustrate_step(journey_id, step_id, step.title, step.core_question or step.description,
                                  content, journey.age_group, uid)
    except Exception:
        logger.warning("step illustration task failed journey=%s step=%s", journey_id, step_id, exc_info=True)


def _cached_step_content(uid: str, journey_id: str, step_id: str):
    """Access check + cache lookup → (school_id, cached row or None). Sync, so
    the endpoint runs it in the threadpool rather than on the event loop."""
    school_id = assert_can_read_journey(uid, journey_id)
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT content, prompt_version, image_url FROM step_content "
                    "WHERE journey_id = %s AND step_id = %s",
                    (journey_id, step_id),
                )
                return school_id, cur.fetchone()
    except Exception:
        return school_id, None


def _generation_context(uid: str, journey_id: str, step_id: str):
    """Budget check + journey/step lookup for a cache miss (sync, threadpool)."""
    allowed, reason = check_budget(uid)
    if not allowed:
        raise HTTPException(status_code=402, detail={"error": reason, "upgrade_url": "/pricing"})
    journey = _db_journey(journey_id) or _journey_map.get(journey_id)
    if not journey:
        raise HTTPException(status_code=404, detail="Journey not found")
    step = next((s for s in journey.steps if s.id == step_id), None)
    if not step:
        raise HTTPException(status_code=404, detail="Step not found")
    return journey, step


def _store_generated_step(uid, journey_id, step_id, content, quiz_anchors, in_tok, out_tok):
    model = get_config("step_content")["model"]
    record_usage(uid, in_tok, out_tok, model, interaction_type="step_content")
    try:
        upsert_step_content(journey_id, step_id, content, quiz_anchors, model, overwrite=True)
    except Exception:
        pass


@router.get(
    "/{journey_id}/steps/{step_id}/content",
    response_model=StepContentResponse,
    summary="Get or generate step content",
)
async def get_step_content(
    journey_id: str,
    step_id: str,
    background_tasks: BackgroundTasks,
    ctx: tuple = Depends(get_active_acting_uid),
):
    """Returns AI-generated lesson content for a step. Checks cache first.

    Cached content generated under an older prompt version is served immediately
    and refreshed in the background, so quality improvements reach existing
    journeys without blocking the reader.
    """
    uid, _ = ctx
    # A class opens the same lesson at once: keep the DB work off the event
    # loop (SC-802 / PERF-02).
    school_id, cached = await run_in_threadpool(_cached_step_content, uid, journey_id, step_id)
    if cached:
        # School courses show exactly what the teacher published.
        if not school_id and (cached.get("prompt_version") or 1) < CONTENT_PROMPT_VERSION:
            background_tasks.add_task(
                _regenerate_step_task, journey_id, step_id, uid, None
            )
        if not school_id and not cached.get("image_url"):
            # Steps written before pictures existed (or whose picture failed) get one now.
            background_tasks.add_task(_illustrate_step_task, uid, journey_id, step_id, cached["content"])
        return StepContentResponse(
            journey_id=journey_id, step_id=step_id,
            content=cached["content"], cached=True, image_url=cached.get("image_url"),
        )

    if school_id:
        # Never generate for a school course: students only see published content.
        raise HTTPException(status_code=409, detail={
            "error": "content_not_published",
            "message": "This step hasn't been published yet.",
        })

    # Cache miss — check budget before spending tokens
    journey, step = await run_in_threadpool(_generation_context, uid, journey_id, step_id)

    try:
        content, quiz_anchors, in_tok, out_tok = await _generate_step_for_journey(
            journey, step, uid
        )
    except ValueError as e:
        logger.warning("step content upstream error", extra={"journey_id": journey_id, "step_id": step_id, "error": str(e)})
        raise HTTPException(status_code=502, detail=str(e))
    except _openai.RateLimitError:
        logger.warning("openai quota exceeded for step content", extra={"journey_id": journey_id, "step_id": step_id})
        raise HTTPException(status_code=503, detail="AI service temporarily unavailable. Please try again later.")
    except Exception:
        logger.exception("step content generation failed", extra={"journey_id": journey_id, "step_id": step_id})
        raise HTTPException(status_code=500, detail="Failed to generate step content.")

    await run_in_threadpool(_store_generated_step, uid, journey_id, step_id,
                            content, quiz_anchors, in_tok, out_tok)
    background_tasks.add_task(_illustrate_step_task, uid, journey_id, step_id, content)

    return StepContentResponse(
        journey_id=journey_id, step_id=step_id, content=content, cached=False,
    )


@router.get(
    "/{journey_id}/steps/{step_id}/visual",
    response_model=StepVisualResponse,
    summary="Get the planned visual for a step, if any",
)
def get_step_visual(journey_id: str, step_id: str, ctx: tuple = Depends(get_active_acting_uid)):
    """Read-only — never triggers planning. Planning happens as a side effect
    of step content generation (ai_service.warm_journey_steps /
    _generate_step_for_journey), gated by VISUAL_INTELLIGENCE_ENABLED.
    "pending" means content generation hasn't reached this step yet;
    "unavailable" means it was planned and no visual applies (NONE/TEXT_ONLY).
    """
    from app.core.config import settings
    from app.services.eve_qa_service import is_servable

    assert_can_read_journey(ctx[0], journey_id)
    qa_on = settings.EVE_QA_ENABLED
    row = get_step_visual_row(journey_id, step_id, with_qa=qa_on)
    if row is None:
        return StepVisualResponse(journey_id=journey_id, step_id=step_id, status="pending")
    # EVE QA: a blocked VLO, or one awaiting review, is never shown (text stays).
    withheld = row["vlo_id"] is not None and (
        row.get("vlo_status") == "blocked" or (qa_on and not is_servable(row.get("qa_verdict")))
    )
    if row["vlo_id"] is None or withheld:
        return StepVisualResponse(
            journey_id=journey_id, step_id=step_id, status="unavailable",
            strategy=row["selected_strategy"],
        )
    from app.services import visual_presentation_service as present

    recipe = row["recipe"] or None
    return StepVisualResponse(
        journey_id=journey_id, step_id=step_id, status="ready",
        strategy=row["selected_strategy"], vlo_id=str(row["vlo_id"]), modality=row["modality"],
        renderer_type=row["renderer_type"], recipe=recipe,
        pedagogical_role=row["pedagogical_role"],
        asset_url=row["asset_url"], asset_type=row["asset_type"],
        attribution=row["asset_attribution"], license_type=row["asset_license_type"],
        # EVE Phase 4: alt text for every visual; a motion hint with a static variant.
        alt_text=present.alt_text(renderer_type=row["renderer_type"], recipe=recipe, modality=row["modality"],
                                  description=row.get("visual_description"), attribution=row["asset_attribution"]),
        motion=present.motion(renderer_type=row["renderer_type"], recipe=recipe, modality=row["modality"],
                              pedagogical_role=row["pedagogical_role"]),
    )


class VisualReportRequest(BaseModel):
    vloId: str = Field(..., min_length=1, max_length=64)
    reason: Literal["wrong", "confusing", "inappropriate", "broken", "other"]
    note: Optional[str] = Field(None, max_length=500)


@router.post(
    "/{journey_id}/steps/{step_id}/visual/report",
    status_code=202,
    summary="Report a problem with a step's visual",
)
@limiter.limit("10/hour")
def report_step_visual(
    request: Request, journey_id: str, step_id: str, body: VisualReportRequest,
    ctx: tuple = Depends(get_active_acting_uid),
):
    """EVE QA (blueprint 12.5): the visual is taken down at once and goes to
    the admin review queue. Only the visual actually planned for this step
    can be reported."""
    from app.core.config import settings
    from app.services.eve_qa_service import report_visual

    uid, _ = ctx
    assert_can_read_journey(uid, journey_id)
    if not settings.EVE_QA_ENABLED:
        return {"status": "disabled"}
    row = get_step_visual_row(journey_id, step_id)
    if row is None or row["vlo_id"] is None or str(row["vlo_id"]) != body.vloId:
        raise HTTPException(status_code=404, detail={"error": "visual_not_found", "message": "No such visual on this step"})
    report_visual(body.vloId, uid, body.reason, body.note)
    return {"status": "reported"}


@router.post(
    "/{journey_id}/steps/{step_id}/visual/events",
    status_code=202,
    summary="Record a visual telemetry event",
)
def post_step_visual_event(
    journey_id: str, step_id: str, body: VisualEventRequest, ctx: tuple = Depends(get_acting_uid),
):
    """Best-effort — a telemetry write failure must never surface to the
    learner (spec section 22 has no notion of a required event)."""
    from app.core.config import settings
    uid, _ = ctx
    assert_can_read_journey(uid, journey_id)
    if not settings.VISUAL_TELEMETRY_ENABLED:
        return {"status": "disabled"}
    event = VisualEvent(
        eventType=body.eventType, userId=uid, courseId=journey_id, lessonId=step_id,
        vloId=body.vloId, sessionId=body.sessionId, eventData=body.eventData,
    )
    try:
        record_visual_event(event)
    except Exception:
        logger.warning("visual telemetry write failed", extra={"journey_id": journey_id, "step_id": step_id})
    return {"status": "recorded"}


@router.post(
    "/{journey_id}/steps/{step_id}/content/regenerate",
    response_model=StepContentResponse,
    summary="Regenerate step content (fresh, more specific take)",
)
@limiter.limit("10/hour")
async def regenerate_step_content(
    request: Request,
    journey_id: str,
    step_id: str,
    ctx: tuple = Depends(get_active_acting_uid),
):
    """Force-regenerates a step's content, overwriting the cache."""
    uid, _ = ctx
    if assert_can_read_journey(uid, journey_id):
        raise HTTPException(status_code=409, detail={
            "error": "content_locked",
            "message": "School course content is edited by the teacher in the course builder.",
        })
    allowed, reason = check_budget(uid)
    if not allowed:
        raise HTTPException(status_code=402, detail={"error": reason, "upgrade_url": "/pricing"})

    journey = _db_journey(journey_id) or _journey_map.get(journey_id)
    if not journey:
        raise HTTPException(status_code=404, detail="Journey not found")
    step = next((s for s in journey.steps if s.id == step_id), None)
    if not step:
        raise HTTPException(status_code=404, detail="Step not found")

    try:
        content, quiz_anchors, in_tok, out_tok = await _generate_step_for_journey(
            journey, step, uid,
            refinement_note=(
                "The learner asked for a fresh take on this step. Produce substantially "
                "different content: different examples, different angle, more specific detail."
            ),
        )
    except ValueError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except _openai.RateLimitError:
        raise HTTPException(status_code=503, detail="AI service temporarily unavailable. Please try again later.")
    except Exception:
        logger.exception("step regeneration failed", extra={"journey_id": journey_id, "step_id": step_id})
        raise HTTPException(status_code=500, detail="Failed to regenerate step content.")

    model = get_config("step_content")["model"]
    record_usage(uid, in_tok, out_tok, model, interaction_type="step_content")
    try:
        upsert_step_content(journey_id, step_id, content, quiz_anchors, model, overwrite=True)
    except Exception:
        logger.exception("failed to cache regenerated step content")

    return StepContentResponse(
        journey_id=journey_id, step_id=step_id, content=content, cached=False,
    )


# ── Step feedback ─────────────────────────────────────────────────────────────

_REGEN_FEEDBACK_NOTES = {
    "too_generic":  "The learner flagged the previous version as too generic. Rewrite with "
                    "concrete named examples, real numbers, and explicit mechanisms specific to this topic.",
    "too_basic":    "The learner flagged the previous version as too basic. Go deeper: mechanisms, "
                    "edge cases, and nuance — assume they already know the fundamentals.",
    "too_advanced": "The learner flagged the previous version as too advanced. Rebuild from concrete "
                    "everyday examples, define every term, and add one relatable analogy.",
}


class StepFeedbackRequest(BaseModel):
    rating: Literal["up", "down"]
    tag: Optional[Literal["too_generic", "too_basic", "too_advanced", "inaccurate", "loved_it"]] = None
    comment: Optional[str] = Field(None, max_length=500)


@router.post(
    "/{journey_id}/steps/{step_id}/feedback",
    summary="Rate step content; negative tags trigger a background regeneration (never for school courses)",
)
def step_feedback(
    journey_id: str,
    step_id: str,
    body: StepFeedbackRequest,
    background_tasks: BackgroundTasks,
    ctx: tuple = Depends(get_active_acting_uid),
):
    uid, _ = ctx
    school_id = assert_can_read_journey(uid, journey_id)
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO step_feedback (uid, journey_id, step_id, rating, tag, comment)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (uid, journey_id, step_id) DO UPDATE SET
                        rating = EXCLUDED.rating,
                        tag = EXCLUDED.tag,
                        comment = EXCLUDED.comment,
                        created_at = now()
                    """,
                    (uid, journey_id, step_id, body.rating, body.tag, body.comment),
                )
    except Exception:
        logger.exception("failed to store step feedback")
        raise HTTPException(status_code=500, detail="Failed to save feedback")

    regenerating = False
    # Feedback on a school course is kept for the teacher; it never regenerates.
    note = None if school_id else _REGEN_FEEDBACK_NOTES.get(body.tag or "")
    if note:
        background_tasks.add_task(_regenerate_step_task, journey_id, step_id, uid, note)
        regenerating = True

    return {"ok": True, "regenerating": regenerating}
