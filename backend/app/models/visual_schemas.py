"""Domain contracts for the ECALT Visual Intelligence Layer.

The planner LLM produces a VisualPlan; the deterministic router turns it into
a VisualStrategy. Renderers (Phase 2), retrieval (Phase 5), generation
(Phase 6), and telemetry (Phase 4, VisualEvent below) all build on these.
"""
import uuid
from datetime import datetime, timezone

from pydantic import BaseModel, Field, field_validator
from typing import List, Literal, Optional

PedagogicalRole = Literal[
    "hook", "anchor", "explain", "compare", "demonstrate", "simulate", "practice", "recap",
]

VisualModality = Literal[
    "none",
    "native_diagram",
    "progressive_reveal",
    "animated_process",
    "interactive",
    "simulation",
    "retrieved_image",
    "retrieved_video",
    "generated_image",
    "generated_video",
]

# Deterministic router output. NATIVE_INTERACTIVE/NATIVE_ANIMATION are folded
# into NATIVE_RENDER for v1 since no renderer registry exists yet (Phase 2).
VisualStrategy = Literal[
    "NONE",
    "REUSE_VLO",
    "OWN_ASSET",  # EVE Phase 3: an existing image found by brief similarity
    "NATIVE_RENDER",
    "RETRIEVE_LICENSED_ASSET",
    "GENERATE_IMAGE",
    "GENERATE_VIDEO",
    "TEXT_ONLY",
]

BASE_PATTERNS = (
    "process_flow", "cycle", "cause_effect", "comparison", "timeline",
    "hierarchy", "part_to_whole", "before_after", "quantity_comparison",
    "progressive_sequence",
)
# EVE Phase 4 templates. Offered by the planner and picked by the router only
# while EVE_TEMPLATES_V2_ENABLED is on: the frontend renders nothing for a
# pattern it has no renderer for, so they wait for the renderers to ship.
TEMPLATE_V2_PATTERNS = (
    "equation_reveal", "plot", "number_line", "scale_compare", "trajectory",
    "cutaway", "map_overlay",
)
VISUAL_PATTERNS = BASE_PATTERNS + TEMPLATE_V2_PATTERNS


def active_patterns(extended: bool) -> tuple[str, ...]:
    return VISUAL_PATTERNS if extended else BASE_PATTERNS


class ConceptProperties(BaseModel):
    requiresMotion: bool = False
    requiresSpatialUnderstanding: bool = False
    requiresRealWorldContext: bool = False
    benefitsFromInteraction: bool = False
    requiresQuantitativeManipulation: bool = False


class VisualConcept(BaseModel):
    canonicalName: str
    conceptKey: str


class VisualPlan(BaseModel):
    version: Literal["1.0"] = "1.0"
    visualRequired: bool
    priority: Literal["low", "medium", "high"] = "low"

    concept: VisualConcept
    learningObjective: str
    pedagogicalRole: PedagogicalRole

    conceptProperties: ConceptProperties = Field(default_factory=ConceptProperties)

    recommendedModality: VisualModality = "none"
    fallbackModalities: List[VisualModality] = Field(default_factory=list)

    visualPattern: Optional[str] = None
    visualDescription: str = ""

    generationAllowed: bool = False
    estimatedPedagogicalValue: float = Field(0, ge=0, le=1)

    # EVE Phase 3 (blueprint 4.2 VisualBrief). The planner sets the first
    # four; finalize_brief() sets the rest in code, never the model.
    # factual defaults to True: a visual that must be accurate is never sent
    # to image generation (T2+), only to code-drawn or licensed real visuals.
    factual: bool = True
    aspect: Literal["16:9", "4:3", "1:1", "3:4"] = "16:9"
    textOverlay: bool = False
    sourceFacts: List[str] = Field(default_factory=list)
    briefId: Optional[str] = None
    safety: Optional[Literal["minor", "general"]] = None
    freshnessEpoch: int = 0

    @field_validator("sourceFacts", mode="before")
    @classmethod
    def _trim_facts(cls, value):
        if not isinstance(value, list):
            return []
        return [str(v)[:200] for v in value if str(v).strip()][:8]

    model_config = {
        "json_schema_extra": {
            "example": {
                "version": "1.0",
                "visualRequired": True,
                "priority": "high",
                "concept": {"canonicalName": "Photosynthesis", "conceptKey": "photosynthesis"},
                "learningObjective": "Understand the conversion of light energy into chemical energy",
                "pedagogicalRole": "explain",
                "conceptProperties": {
                    "requiresMotion": True,
                    "requiresSpatialUnderstanding": False,
                    "requiresRealWorldContext": False,
                    "benefitsFromInteraction": False,
                    "requiresQuantitativeManipulation": False,
                },
                "recommendedModality": "animated_process",
                "fallbackModalities": ["native_diagram"],
                "visualPattern": "process_flow",
                "visualDescription": "Sunlight entering a leaf and being converted into glucose",
                "generationAllowed": False,
                "estimatedPedagogicalValue": 0.8,
            }
        }
    }


class StepVisualResponse(BaseModel):
    """Read-only view of the planned visual for one journey step (spec §13's
    GET /api/v1/visual/:vloId, adapted to ECALT's step-scoped granularity —
    see backend/plans/visual-intelligence/README.md §1)."""
    journey_id: str
    step_id: str
    status: Literal["none", "ready", "pending", "unavailable"]
    strategy: Optional[VisualStrategy] = None
    vlo_id: Optional[str] = None  # needed by the frontend to attribute telemetry events
    modality: Optional[VisualModality] = None
    renderer_type: Optional[str] = None
    recipe: Optional[dict] = None
    pedagogical_role: Optional[PedagogicalRole] = None
    # Set instead of renderer_type/recipe for retrieved/generated-image VLOs
    # (modality "retrieved_image" | "generated_image") -- see
    # visual_orchestrator_service._try_retrieval / _try_image_generation.
    asset_url: Optional[str] = None
    asset_type: Optional[str] = None
    attribution: Optional[str] = None
    license_type: Optional[str] = None
    # EVE Phase 4: every visual has alt text and a motion hint with a static
    # variant for prefers-reduced-motion (visual_presentation_service).
    alt_text: Optional[str] = None
    motion: Optional[dict] = None


VisualEventType = Literal[
    "visual_impression", "visual_started", "visual_completed",
    "visual_replayed", "visual_skipped", "visual_interaction", "visual_error",
]


class VisualEvent(BaseModel):
    """Frontend telemetry payload (spec §22). userId is optional — sparks and
    other unauthenticated surfaces may emit these without a logged-in user.
    eventData is caller-controlled free-form data; keep it to interaction
    shape (e.g. {"action": "slider_change", "from": 10, "to": 25}), never
    learner-identifying content (spec §22)."""
    eventId: str = Field(default_factory=lambda: str(uuid.uuid4()))
    eventType: VisualEventType
    userId: Optional[str] = None
    courseId: str
    lessonId: str
    vloId: str
    sessionId: str
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    eventData: dict = Field(default_factory=dict)


class VisualEventRequest(BaseModel):
    """POST body for the telemetry endpoint — journey_id/step_id/userId come
    from the URL path and auth context, not the client, so they can't be
    spoofed to attribute events to someone else's journey/user."""
    eventType: VisualEventType
    vloId: str
    sessionId: str
    eventData: dict = Field(default_factory=dict)


# The blueprint's VisualBrief is our VisualPlan plus the Phase 3 fields.
VisualBrief = VisualPlan

# Bump to make every brief id new (forces fresh assets instead of reuse).
BRIEF_FRESHNESS_EPOCH = 1


def finalize_brief(plan: VisualPlan, grade_band: str, minor_bands=frozenset({"kids", "teens", "all"})) -> VisualPlan:
    """Fill the code-owned brief fields: safety profile, freshness epoch and
    briefId, a stable hash of everything that decides what the visual shows.
    Two steps that ask for the same visual get the same briefId, which is
    what dedup and the in-flight claim key on."""
    import hashlib
    import json

    plan.safety = "minor" if grade_band in minor_bands else "general"
    plan.freshnessEpoch = BRIEF_FRESHNESS_EPOCH
    key = {
        "concept": plan.concept.conceptKey.strip().lower(),
        "objective": plan.learningObjective.strip().lower(),
        "description": plan.visualDescription.strip().lower(),
        "modality": plan.recommendedModality,
        "pattern": plan.visualPattern,
        "factual": plan.factual,
        "aspect": plan.aspect,
        "text": plan.textOverlay,
        "safety": plan.safety,
        "epoch": plan.freshnessEpoch,
    }
    plan.briefId = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:32]
    return plan


def visual_plan_text_only(concept_key: str, learning_objective: str) -> VisualPlan:
    """The graceful-degradation plan used when the planner call fails or is
    disabled — never blocks journey generation (spec section 27)."""
    return VisualPlan(
        visualRequired=False,
        concept=VisualConcept(canonicalName=concept_key, conceptKey=concept_key),
        learningObjective=learning_objective,
        pedagogicalRole="explain",
        visualDescription="",
    )
