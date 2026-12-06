"""Visual Intelligence Layer — Phase 1: VLO/plan persistence and cache keys.

Hashing follows the scheme in backend/plans/visual-intelligence/README.md /
spec section 15 (visual-plan / VLO cache keys), truncated to 16 hex chars —
plenty of collision resistance for a cache key, and short enough to stay
readable in a unique index.
"""
import hashlib
import json

from app.core.database import get_db
from app.models.visual_schemas import VisualPlan


def _qa_columns() -> bool:
    """The QA columns (migration 028) are only read while EVE QA is on, so
    this module keeps working against a database without 028."""
    from app.core.config import settings
    return bool(settings.EVE_QA_ENABLED)


def hash_text(value: str) -> str:
    return hashlib.sha256(value.strip().lower().encode("utf-8")).hexdigest()[:16]


def concept_hash(concept_key: str) -> str:
    return hash_text(concept_key)


def objective_hash(learning_objective: str) -> str:
    return hash_text(learning_objective)


def find_reusable_vlo(
    concept_key: str, learning_objective: str, grade_band: str, modality: str, min_version: int = 1,
) -> dict | None:
    """Exact-match VLO lookup (spec section 16, step 2: exact VLO match -> reuse).

    Compatible-but-not-exact matching (step 3) is deferred — v1 only reuses
    when concept + objective + grade band + modality all line up.

    min_version implements spec section 15's versioning principle: bumping a
    renderer/recipe-prompt version (visual_recipe_service.RECIPE_PROMPT_VERSION)
    makes VLOs built under older versions invisible to reuse without deleting
    them — the next plan for that step creates a fresh, higher-version VLO
    instead (lazy regeneration, same pattern as ai_service.CONTENT_PROMPT_VERSION).
    """
    if modality == "none":
        return None
    obj_hash = objective_hash(learning_objective)
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, concept_key, learning_objective_hash, grade_band, modality,
                       pedagogical_role, renderer_type, recipe, content_hash, version,
                       status, effectiveness_score, reuse_count{qa_col}
                FROM visual_learning_objects
                WHERE concept_key = %s
                  AND learning_objective_hash = %s
                  AND grade_band = %s
                  AND modality = %s
                  AND status = 'active'
                  AND version >= %s
                ORDER BY version DESC
                LIMIT 1
                """.format(qa_col=", qa_verdict" if _qa_columns() else ""),
                (concept_key, obj_hash, grade_band, modality, min_version),
            )
            row = cur.fetchone()
            return dict(row) if row else None


_VLO_INSERT_SQL = """
    INSERT INTO visual_learning_objects
        (concept_key, learning_objective_hash, grade_band, modality,
         pedagogical_role, renderer_type, recipe, content_hash, version, status{extra_cols})
    VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s{extra_vals})
    ON CONFLICT (concept_key, learning_objective_hash, grade_band, modality, content_hash, version)
    DO UPDATE SET updated_at = now(){extra_update}
    RETURNING id
"""


def _insert_vlo(cur, concept_key, learning_objective, grade_band, modality,
                pedagogical_role, renderer_type, recipe, version, qa_verdict=None, brief_id=None) -> str:
    """qa_verdict is written on a NEW row only (EVE Phase 2: set at birth so a
    VLO is never briefly servable before QA lands). On conflict with an
    existing row the caller records the verdict separately. The column is
    only named when a verdict is given, so this works before migration 028
    while EVE_QA_ENABLED is off."""
    status = "blocked" if qa_verdict == "rejected" else "active"
    params = [
        concept_key, objective_hash(learning_objective), grade_band, modality, pedagogical_role,
        renderer_type, json.dumps(recipe), hash_text(json.dumps(recipe, sort_keys=True)), version, status,
    ]
    extra_cols, extra_vals, extra_update = "", "", ""
    if qa_verdict is not None:
        extra_cols += ", qa_verdict, qa_checked_at"
        extra_vals += ", %s, now()"
        params.append(qa_verdict)
    # EVE Phase 3 (migration 029): only named when the router passes one.
    if brief_id is not None:
        extra_cols += ", brief_id"
        extra_vals += ", %s"
        extra_update = ", brief_id = COALESCE(visual_learning_objects.brief_id, EXCLUDED.brief_id)"
        params.append(brief_id)
    sql = _VLO_INSERT_SQL.format(extra_cols=extra_cols, extra_vals=extra_vals, extra_update=extra_update)
    cur.execute(sql, params)
    return cur.fetchone()["id"]


def create_active_vlo(
    concept_key: str,
    learning_objective: str,
    grade_band: str,
    modality: str,
    pedagogical_role: str,
    renderer_type: str,
    recipe: dict,
    version: int = 1,
    qa_verdict: str | None = None,
    brief_id: str | None = None,
) -> str:
    """Insert a freshly-rendered VLO as immediately active — v1 has no async
    render/validate step (the recipe is already schema-validated by the
    caller), so there's nothing left to wait on. The identity unique index
    (which includes `version`) makes this idempotent: a concurrent request
    for the same concept+objective+grade+modality+recipe+version reuses the
    same row instead of racing to create duplicates."""
    with get_db() as conn:
        with conn.cursor() as cur:
            return _insert_vlo(cur, concept_key, learning_objective, grade_band, modality,
                               pedagogical_role, renderer_type, recipe, version, qa_verdict, brief_id)


def create_active_vlo_with_asset(vlo: dict, asset: dict) -> str:
    """Create an asset-backed VLO and its asset in ONE transaction (EVE
    Phase 0 finding F2: two retrieved_image VLOs were left with no asset, so
    they rendered nothing). `vlo` holds create_active_vlo's arguments,
    `asset` holds create_visual_asset's (minus vlo_id). Returns the VLO id."""
    with get_db() as conn:
        with conn.cursor() as cur:
            vlo_id = _insert_vlo(
                cur, vlo["concept_key"], vlo["learning_objective"], vlo["grade_band"], vlo["modality"],
                vlo["pedagogical_role"], vlo.get("renderer_type"), vlo.get("recipe") or {}, vlo.get("version", 1),
                vlo.get("qa_verdict"), vlo.get("brief_id"),
            )
            _insert_asset(cur, vlo_id, **asset)
            return vlo_id


def record_vlo_reuse(vlo_id: str) -> None:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE visual_learning_objects SET reuse_count = reuse_count + 1, updated_at = now() WHERE id = %s",
                (vlo_id,),
            )


_ASSET_COLUMNS = (
    "asset_type", "storage_key", "external_url", "source_type", "source_name",
    "license_type", "license_url", "attribution", "commercial_use_allowed",
    "modification_allowed", "width", "height", "file_size_bytes", "status",
    # Provenance (EVE blueprint 4.8, migration 027)
    "prompt_hash", "model_version", "cost_cents", "qa_verdict", "expires_at", "ai_generated", "track",
)
_ASSET_DEFAULTS = {"status": "active", "ai_generated": False, "track": "A"}


def _insert_asset(cur, vlo_id: str, **fields) -> str:
    unknown = set(fields) - set(_ASSET_COLUMNS)
    if unknown:
        raise ValueError(f"unknown visual_assets columns: {sorted(unknown)}")
    if "asset_type" not in fields:
        raise ValueError("asset_type is required")
    values = {**_ASSET_DEFAULTS, **fields}
    cols = ["vlo_id"] + [c for c in _ASSET_COLUMNS if c in values]
    params = [vlo_id] + [values[c] for c in cols[1:]]
    cur.execute(
        f"INSERT INTO visual_assets ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id",
        params,
    )
    return cur.fetchone()["id"]


def create_visual_asset(vlo_id: str, asset_type: str, **fields) -> str:
    """Attach a retrieved or generated asset to a VLO (spec section 6.2,
    shared by Phase 5 retrieval and Phase 6 generation). Column names in
    `fields` are whitelisted by _ASSET_COLUMNS."""
    with get_db() as conn:
        with conn.cursor() as cur:
            return _insert_asset(cur, vlo_id, asset_type=asset_type, **fields)


def get_asset_provenance(asset_id: str) -> dict | None:
    """Everything known about where an asset came from (blueprint 4.8):
    licence, model, prompt hash, cost, QA verdict, and the VLO and plans
    that use it."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT a.id, a.vlo_id, a.asset_type, a.external_url, a.storage_key, a.source_type,
                       a.source_name, a.license_type, a.license_url, a.attribution,
                       a.commercial_use_allowed, a.modification_allowed, a.prompt_hash,
                       a.model_version, a.cost_cents, a.qa_verdict, a.expires_at, a.ai_generated,
                       a.track, a.status, a.created_at,
                       v.concept_key, v.modality, v.grade_band, v.version AS vlo_version, v.reuse_count
                  FROM visual_assets a
                  JOIN visual_learning_objects v ON v.id = a.vlo_id
                 WHERE a.id = %s
                """,
                (asset_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            result = dict(row)
            cur.execute(
                "SELECT journey_id, step_id, selected_strategy, planner_model, created_at "
                "FROM visual_plans WHERE vlo_id = %s ORDER BY created_at DESC LIMIT 50",
                (row["vlo_id"],),
            )
            result["used_by_plans"] = [dict(r) for r in cur.fetchall()]
            return result


def set_effectiveness_score(vlo_id: str, score: float) -> None:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE visual_learning_objects SET effectiveness_score = %s, updated_at = now() WHERE id = %s",
                (score, vlo_id),
            )


def get_step_visual(journey_id: str, step_id: str, with_qa: bool = False) -> dict | None:
    """Read-only join of visual_plans -> visual_learning_objects -> (most
    recent active) visual_assets for the API layer (spec section 13). None
    means no plan exists yet for this step — the caller (endpoint)
    distinguishes that from "planned but no visual needed" using the row's
    own selected_strategy/execution_status.

    renderer_type is set for native-render VLOs (recipe holds the typed
    data); asset_url is set instead for retrieved/generated-image VLOs
    (renderer_type/recipe are empty for those) -- see
    visual_orchestrator_service._try_retrieval / _try_image_generation.
    """
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.selected_strategy, p.execution_status,
                       p.plan->>'visualDescription' AS visual_description,
                       v.id AS vlo_id, v.modality, v.renderer_type, v.recipe, v.pedagogical_role,
                       v.status AS vlo_status, {qa_col}
                       a.external_url AS asset_url, a.asset_type AS asset_type,
                       a.attribution AS asset_attribution, a.license_type AS asset_license_type,
                       a.source_name AS asset_source_name
                FROM visual_plans p
                LEFT JOIN visual_learning_objects v ON v.id = p.vlo_id
                LEFT JOIN LATERAL (
                    SELECT external_url, asset_type, attribution, license_type, source_name
                    FROM visual_assets
                    WHERE vlo_id = v.id AND status = 'active'
                    ORDER BY created_at DESC
                    LIMIT 1
                ) a ON true
                WHERE p.journey_id = %s AND p.step_id = %s
                """.format(qa_col="v.qa_verdict AS qa_verdict," if with_qa else "NULL AS qa_verdict,"),
                (journey_id, step_id),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def upsert_visual_plan(
    journey_id: str,
    step_id: str,
    concept_key: str,
    plan: VisualPlan,
    planner_model: str,
    selected_strategy: str,
    execution_status: str,
    vlo_id: str | None,
    planner_prompt_version: int,
) -> str:
    """Persist the planning decision so 'why did ECALT choose this visual?'
    is always answerable (spec section 6.3). One row per (journey_id, step_id)
    — re-planning a step upserts in place rather than accumulating history."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO visual_plans
                    (journey_id, step_id, concept_key, plan, planner_model,
                     planner_prompt_version, selected_strategy, execution_status, vlo_id)
                VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s)
                ON CONFLICT (journey_id, step_id) DO UPDATE SET
                    concept_key             = EXCLUDED.concept_key,
                    plan                    = EXCLUDED.plan,
                    planner_model           = EXCLUDED.planner_model,
                    planner_prompt_version  = EXCLUDED.planner_prompt_version,
                    selected_strategy       = EXCLUDED.selected_strategy,
                    execution_status        = EXCLUDED.execution_status,
                    vlo_id                  = EXCLUDED.vlo_id,
                    updated_at              = now()
                RETURNING id
                """,
                (
                    journey_id, step_id, concept_key, plan.model_dump_json(), planner_model,
                    planner_prompt_version, selected_strategy, execution_status, vlo_id,
                ),
            )
            return cur.fetchone()["id"]
