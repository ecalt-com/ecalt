"""Visual Intelligence Layer: the deterministic Visual Router.

The planner recommends; this decides. Pure functions, no I/O, no LLM calls.

EVE Phase 3 (plans/eve-visual-engine, blueprint 4.3 and 5.4) turns the single
choice into a ladder: every strategy the flags allow gets a capability-fit
score for this brief, those below the minimum fit are dropped, and the rest
are ordered cheapest tier first. The orchestrator walks the ladder, so a
failure at one tier escalates to the next. Factual briefs never reach
generation (T2+): only code-drawn (T0) and real licensed visuals (T1).

Unified order (README "two ladders disagree"): exact reuse, own-asset
similarity search (T0, orchestrator), then this ladder.
"""
from dataclasses import dataclass

from app.models.visual_schemas import VisualPlan, VisualStrategy, active_patterns


@dataclass
class RouterFlags:
    native_render_enabled: bool = False
    retrieval_enabled: bool = False
    image_generation_enabled: bool = False
    video_generation_enabled: bool = False
    extended_templates: bool = False  # EVE Phase 4 patterns (EVE_TEMPLATES_V2_ENABLED)


@dataclass(frozen=True)
class RouteOption:
    strategy: str
    tier: str
    fit: float


STRATEGY_TIER = {
    "REUSE_VLO": "T0",
    "OWN_ASSET": "T0",
    "NATIVE_RENDER": "T0",
    "RETRIEVE_LICENSED_ASSET": "T1",
    "GENERATE_IMAGE": "T2",
    "GENERATE_VIDEO": "T4",
}
_TIER_RANK = {"T0": 0, "T1": 1, "T2": 2, "T3": 3, "T4": 4, "T5": 5}
DEFAULT_MIN_FIT = 0.5
_APPEARANCE_MODALITIES = ("retrieved_image", "generated_image")


def is_appearance(plan: VisualPlan) -> bool:
    """The objective is what something looks like: a photo, not a diagram."""
    return plan.conceptProperties.requiresRealWorldContext and plan.recommendedModality in _APPEARANCE_MODALITIES


def capability_fit(plan: VisualPlan, strategy: str, extended_templates: bool = False) -> float:
    """0-1: how well a strategy can serve this brief at all. 0 = cannot."""
    if strategy == "NATIVE_RENDER":
        if plan.visualPattern not in active_patterns(extended_templates):
            return 0.0
        # A diagram cannot show what an aurora looks like.
        return 0.3 if is_appearance(plan) else 0.9
    if strategy == "RETRIEVE_LICENSED_ASSET":
        return 0.9 if plan.conceptProperties.requiresRealWorldContext else 0.0
    if strategy == "GENERATE_IMAGE":
        if not plan.generationAllowed or plan.factual:
            return 0.0
        return 0.9 if plan.recommendedModality == "generated_image" else 0.7
    if strategy == "GENERATE_VIDEO":
        if not plan.generationAllowed or plan.factual or plan.recommendedModality != "generated_video":
            return 0.0
        return 0.9
    return 0.0


def build_ladder(plan: VisualPlan, flags: RouterFlags, min_fit: float = DEFAULT_MIN_FIT) -> list[RouteOption]:
    if not plan.visualRequired:
        return []
    enabled = [
        ("NATIVE_RENDER", flags.native_render_enabled),
        ("RETRIEVE_LICENSED_ASSET", flags.retrieval_enabled),
        ("GENERATE_IMAGE", flags.image_generation_enabled),
        ("GENERATE_VIDEO", flags.video_generation_enabled),
    ]
    options = [
        RouteOption(name, STRATEGY_TIER[name], capability_fit(plan, name, flags.extended_templates))
        for name, on in enabled if on
    ]
    options = [o for o in options if o.fit >= min_fit]
    return sorted(options, key=lambda o: (_TIER_RANK[o.tier], -o.fit))


def select_strategy(
    plan: VisualPlan,
    existing_vlo: dict | None,
    flags: RouterFlags,
    min_fit: float = DEFAULT_MIN_FIT,
) -> VisualStrategy:
    if not plan.visualRequired:
        return "NONE"
    if existing_vlo is not None:
        return "REUSE_VLO"
    ladder = build_ladder(plan, flags, min_fit)
    return ladder[0].strategy if ladder else "TEXT_ONLY"


def tier_of(strategy: str | None) -> str | None:
    return STRATEGY_TIER.get(strategy or "")
