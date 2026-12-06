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
