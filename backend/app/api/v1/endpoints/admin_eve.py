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

_SCOPE_PREFIXES = ("track:", "tier:", "provider:")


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
