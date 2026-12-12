"""EVE admin endpoints (plans/eve-visual-engine Phase 1): budget status,
budget knobs, kill switches and asset provenance. Admin only. Plain `def`
handlers: all work is sync DB, so FastAPI runs them in its threadpool."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.auth import get_admin_user
from app.services import eve_cost_governor_service as governor
from app.services import visual_registry_service

router = APIRouter()

_SCOPE_PREFIXES = ("track:", "tier:", "provider:", "publisher:")


class ConfigUpdate(BaseModel):
    value: float = Field(..., ge=0)


class KillSwitchUpdate(BaseModel):
    tripped: bool
    reason: Optional[str] = Field(None, max_length=200)


@router.get("/budget")
def get_budget(_uid: str = Depends(get_admin_user)):
    """Caps, today's ledger, month-to-date, switches and open breakers."""
    status = governor.budget_status()
    status["global"] = governor.global_spend_status()
    return status


@router.put("/config/{key}")
def update_config(key: str, body: ConfigUpdate, _uid: str = Depends(get_admin_user)):
    if key not in governor.DEFAULT_BUDGET_CONFIG:
        raise HTTPException(status_code=404, detail={"error": "unknown_budget_key",
                                                     "message": f"Known keys: {sorted(governor.DEFAULT_BUDGET_CONFIG)}"})
    if key.endswith("_pct") and body.value > 100:
        raise HTTPException(status_code=422, detail={"error": "invalid_value", "message": "Percentages must be 0-100"})
    if key.endswith(("_score", "_fit", "_similarity")) and body.value > 1:
        raise HTTPException(status_code=422, detail={"error": "invalid_value", "message": "Scores must be 0-1"})
    governor.set_budget_config(key, body.value)
    return {"key": key, "value": body.value}


@router.put("/kill-switches/{scope}")
def update_kill_switch(scope: str, body: KillSwitchUpdate, uid: str = Depends(get_admin_user)):
    if not (scope == "eve" or (scope.startswith(_SCOPE_PREFIXES) and len(scope.split(":", 1)[1]) > 0)):
        raise HTTPException(status_code=422, detail={"error": "invalid_scope",
                                                     "message": "Use eve, track:<A|B>, tier:<T..|brief>, provider:<name>"})
    governor.set_kill_switch(scope, body.tripped, body.reason, uid)
    return {"scope": scope, "tripped": body.tripped}


@router.get("/provenance/{asset_id}")
def get_provenance(asset_id: str, _uid: str = Depends(get_admin_user)):
    try:
        result = visual_registry_service.get_asset_provenance(asset_id)
    except Exception:
        result = None  # malformed uuid reaches Postgres as an error; treat as not found
    if result is None:
        raise HTTPException(status_code=404, detail={"error": "asset_not_found", "message": "No such asset"})
    return result


# ── Template preview (Phase 4) ────────────────────────────────────────────────

class TemplatePreview(BaseModel):
    pattern: str = Field(..., min_length=2, max_length=40)
    recipe: dict


@router.post("/templates/preview")
def preview_template(body: TemplatePreview, _uid: str = Depends(get_admin_user)):
    """Check a recipe the way the planner does (schema + maths/physics checks)
    and return it with the alt text and motion a learner would get. Nothing is
    stored. Works whether or not EVE_TEMPLATES_V2_ENABLED is on, so the
    renderers can be checked before the flag goes on."""
    from pydantic import ValidationError

    from app.models.visual_recipe_schemas import PATTERN_SCHEMAS, validate_recipe
    from app.services import visual_presentation_service as present

    if body.pattern not in PATTERN_SCHEMAS:
        raise HTTPException(status_code=404, detail={"error": "unknown_pattern",
                                                     "message": f"One of {sorted(PATTERN_SCHEMAS)}"})
    try:
        recipe = validate_recipe(body.pattern, body.recipe).model_dump()
    except ValidationError as e:
        errors = [err.get("msg", "") for err in e.errors()][:5]
        raise HTTPException(status_code=422, detail={"error": "invalid_recipe", "message": "; ".join(errors)})
    return {
        "pattern": body.pattern,
        "recipe": recipe,
        "alt_text": present.alt_text(renderer_type=body.pattern, recipe=recipe, modality="native_render",
                                     description=None, attribution=None),
        "motion": present.motion(renderer_type=body.pattern, recipe=recipe, modality="native_render",
                                 pedagogical_role=None),
    }


# ── QA review queue (Phase 2) ─────────────────────────────────────────────────

class QADecision(BaseModel):
    decision: str = Field(..., pattern="^(approved|rejected)$")
    reason: Optional[str] = Field(None, max_length=500)


@router.get("/qa/queue")
def get_qa_queue(status: str = "needs_review", limit: int = 50, _uid: str = Depends(get_admin_user)):
    """needs_review (waiting, not shown), sample (weekly spot checks, still
    shown) or rejected. Oldest first."""
    from app.services import eve_qa_service
    if status not in eve_qa_service.QUEUE_FILTERS:
        raise HTTPException(status_code=422, detail={"error": "invalid_status",
                                                     "message": f"Use one of {sorted(eve_qa_service.QUEUE_FILTERS)}"})
    return {"status": status, "items": eve_qa_service.review_queue(status, max(1, min(limit, 200)))}


@router.post("/qa/{vlo_id}/decision")
def decide_qa(vlo_id: str, body: QADecision, uid: str = Depends(get_admin_user)):
    from app.services import eve_qa_service
    try:
        row = eve_qa_service.apply_human_decision(vlo_id, body.decision, uid, body.reason)
    except ValueError:
        raise HTTPException(status_code=422, detail={"error": "invalid_decision", "message": "approved or rejected"})
    except Exception:
        row = None  # malformed uuid
    if row is None:
        raise HTTPException(status_code=404, detail={"error": "vlo_not_found", "message": "No such visual"})
    return {"vlo_id": vlo_id, "qa_verdict": row["qa_verdict"], "status": row["status"]}


@router.get("/qa/stats")
def get_qa_stats(days: int = 30, _uid: str = Depends(get_admin_user)):
    from app.services import eve_qa_service
    return eve_qa_service.qa_stats(max(1, min(days, 365)))


@router.get("/routing/stats")
def get_routing_stats(days: int = 30, _uid: str = Depends(get_admin_user)):
    """EVE Phase 3 acceptance: how many served visuals came from T0/T1."""
    from app.services import eve_routing_service
    return eve_routing_service.routing_stats(max(1, min(days, 365)))


# ── Phase 5: freshness layer and atoms ────────────────────────────────────────

_TOPIC_KEY = r"^[a-z0-9][a-z0-9_.-]{1,59}$"


class TopicUpsert(BaseModel):
    title: str = Field(..., min_length=2, max_length=120)
    enabled: bool = True
    atoms_pilot: bool = False


class SourceCreate(BaseModel):
    kind: str = Field(..., pattern=r"^(wikipedia|rss)$")
    ref: str = Field(..., min_length=2, max_length=500)


class AtomsRequest(BaseModel):
    topic_key: str = Field(..., pattern=_TOPIC_KEY)
    concept_key: str = Field(..., min_length=2, max_length=120)
    level: str = Field("teens", pattern=r"^[a-z_]{2,20}$")
    lang: str = Field("en", pattern=r"^[a-z]{2}(-[A-Z]{2})?$")


def _check_topic_key(topic_key: str) -> None:
    import re
    if not re.match(_TOPIC_KEY, topic_key):
        raise HTTPException(status_code=422, detail={"error": "invalid_topic_key",
                                                     "message": "lower case letters, digits, _ . -"})


@router.get("/freshness/topics")
def get_freshness_topics(_uid: str = Depends(get_admin_user)):
    from app.services import eve_freshness_service as fresh
    return {"topics": fresh.list_topics()}


@router.put("/freshness/topics/{topic_key}")
def put_freshness_topic(topic_key: str, body: TopicUpsert, _uid: str = Depends(get_admin_user)):
    from app.services import eve_freshness_service as fresh
    _check_topic_key(topic_key)
    fresh.upsert_topic(topic_key, body.title, body.enabled, body.atoms_pilot)
    return {"topic_key": topic_key, **body.model_dump()}


@router.post("/freshness/topics/{topic_key}/sources")
def post_freshness_source(topic_key: str, body: SourceCreate, _uid: str = Depends(get_admin_user)):
    from app.services import eve_freshness_service as fresh
    _check_topic_key(topic_key)
    if body.kind == "rss" and not body.ref.startswith("https://"):
        raise HTTPException(status_code=422, detail={"error": "invalid_source", "message": "RSS feeds must be https"})
    try:
        source_id = fresh.add_source(topic_key, body.kind, body.ref.strip())
    except HTTPException as e:
        if e.status_code == 500:
            raise HTTPException(status_code=404, detail={"error": "unknown_topic", "message": "Create the topic first"})
        raise
    return {"id": source_id, "topic_key": topic_key, **body.model_dump()}


@router.get("/freshness/topics/{topic_key}/facts")
def get_freshness_facts(topic_key: str, _uid: str = Depends(get_admin_user)):
    from app.services import eve_freshness_service as fresh
    _check_topic_key(topic_key)
    return {"topic_key": topic_key, "facts": fresh.known_facts(topic_key)}


@router.post("/freshness/refresh")
async def post_freshness_refresh(topic_key: Optional[str] = None, _uid: str = Depends(get_admin_user)):
    """Run the nightly freshness check now (one topic or all)."""
    from app.services import eve_freshness_service as fresh
    if topic_key:
        _check_topic_key(topic_key)
    if not fresh.enabled():
        raise HTTPException(status_code=409, detail={"error": "feature_off", "message": "EVE_FRESHNESS_ENABLED is off"})
    return await fresh.refresh(topic_key)


@router.get("/freshness/report")
def get_freshness_report(days: int = 30, _uid: str = Depends(get_admin_user)):
    """Phase 5 acceptance: cost and changes per topic per day."""
    from app.services import eve_atoms_service as atoms
    from app.services import eve_freshness_service as fresh
    result = fresh.report(max(1, min(days, 365)))
    result["atoms"] = atoms.cost_report()
    return result


@router.post("/atoms")
async def post_atoms(body: AtomsRequest, _uid: str = Depends(get_admin_user)):
    from app.services import eve_atoms_service as atoms
    try:
        return await atoms.get_or_generate(body.topic_key, body.concept_key, body.level, body.lang)
    except atoms.AtomError as e:
        raise HTTPException(status_code=409, detail={"error": "atoms_unavailable", "message": str(e)})


@router.get("/atoms")
def get_atoms(topic_key: str, _uid: str = Depends(get_admin_user)):
    from app.services import eve_atoms_service as atoms
    _check_topic_key(topic_key)
    return {"topic_key": topic_key, "atoms": atoms.list_atoms(topic_key)}


# ── Phase 6: Track B (reach content) ──────────────────────────────────────────

class PackDecision(BaseModel):
    decision: str = Field(..., pattern=r"^(approved|rejected)$")
    platforms: Optional[list[str]] = None
    note: Optional[str] = Field(None, max_length=500)


class CalendarEvent(BaseModel):
    key: str = Field(..., pattern=r"^[a-z0-9][a-z0-9_.-]{1,59}$")
    title: str = Field(..., min_length=3, max_length=200)
    summary: str = Field("", max_length=1000)
    date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")


class PlatformSpecUpdate(BaseModel):
    max_chars: int = Field(..., ge=100, le=5000)
    max_hashtags: int = Field(3, ge=0, le=10)
    allows_links: bool = True
    ai_label: str = Field("Made with AI assistance", min_length=3, max_length=80)
    enabled: bool = True


def _track_b():
    from app.services import eve_track_b_service
    return eve_track_b_service


@router.get("/track-b/trends")
def get_trends(status: Optional[str] = None, limit: int = 100, _uid: str = Depends(get_admin_user)):
    return {"trends": _track_b().list_trends(status, max(1, min(limit, 500)))}


@router.post("/track-b/calendar")
def post_calendar_event(body: CalendarEvent, _uid: str = Depends(get_admin_user)):
    from datetime import date as _date

    from app.services import eve_trend_sources
    eve_trend_sources.add_calendar_event(body.key, body.title, body.summary, _date.fromisoformat(body.date))
    return {"ok": True, "key": body.key}


@router.post("/track-b/run")
async def post_track_b_run(ingest: bool = True, _uid: str = Depends(get_admin_user)):
    """Run the daily pipeline now: packs are generated, nothing is posted."""
    tb = _track_b()
    if not tb.enabled():
        raise HTTPException(status_code=409, detail={"error": "feature_off", "message": "EVE_TRACK_B_ENABLED is off"})
    return await tb.run_pipeline(ingest=ingest)


@router.get("/track-b/packs")
def get_packs(status: Optional[str] = None, limit: int = 50, _uid: str = Depends(get_admin_user)):
    return {"packs": _track_b().list_packs(status, max(1, min(limit, 200)))}


@router.post("/track-b/packs/{pack_id}/decision")
def post_pack_decision(pack_id: str, body: PackDecision, uid: str = Depends(get_admin_user)):
    tb = _track_b()
    try:
        return tb.decide(pack_id, uid, body.decision, body.platforms, body.note)
    except tb.ApprovalError as e:
        raise HTTPException(status_code=409, detail={"error": "decision_refused", "message": str(e)})


@router.post("/track-b/packs/{pack_id}/publish")
async def post_pack_publish(pack_id: str, _uid: str = Depends(get_admin_user)):
    """Publish an approved pack now (same guard as the scheduler: dry-run outside production)."""
    from app.services import eve_publisher_service
    return await eve_publisher_service.publish_pack(pack_id)


@router.get("/track-b/publisher")
def get_publisher_status(_uid: str = Depends(get_admin_user)):
    from app.services import eve_publisher_service as pub
    return {"platforms": {p: dict(zip(("action", "reason"), pub.guard(p))) for p in pub.PUBLISHERS}}


@router.get("/track-b/platform-specs")
def get_platform_specs(_uid: str = Depends(get_admin_user)):
    return {"specs": _track_b().platform_specs()}


@router.put("/track-b/platform-specs/{platform}")
def put_platform_spec(platform: str, body: PlatformSpecUpdate, _uid: str = Depends(get_admin_user)):
    from app.core.database import get_db
    tb = _track_b()
    if platform not in tb.PLATFORMS:
        raise HTTPException(status_code=404, detail={"error": "unknown_platform", "message": f"One of {tb.PLATFORMS}"})
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE platform_specs SET max_chars = %s, max_hashtags = %s, allows_links = %s, ai_label = %s, "
                "enabled = %s, updated_at = now() WHERE platform = %s",
                (body.max_chars, body.max_hashtags, body.allows_links, body.ai_label, body.enabled, platform),
            )
    return {"platform": platform, **body.model_dump()}
