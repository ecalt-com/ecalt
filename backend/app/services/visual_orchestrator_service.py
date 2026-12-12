"""Visual Intelligence Layer — the Visual Orchestrator.

Entry point that ties planner -> registry lookup -> router -> execution ->
persistence together for a single journey step. Called from
ai_service.warm_journey_steps() after step content is already cached, inside
the same BackgroundTasks context image generation uses, so a slow/failed
visual plan never delays or breaks the learner-visible content. Everything
here is inert while settings.VISUAL_INTELLIGENCE_ENABLED is False (the
default — see backend/plans/visual-intelligence/README.md section 2).

Execution order mirrors spec section 16: the router picks the best strategy
given the plan + feature flags, but if executing it fails (recipe generation
error, no retrieval candidate, generation budget exhausted, ...), we fall
through to the next cheaper strategy rather than giving up outright (spec
section 27: "Retrieval failure -> try next strategy"). Each _try_* helper
re-checks its own flag/plan condition, so walking the whole remaining chain
is safe even when some of it is disabled.
"""
import asyncio
import logging

from app.core.config import settings
from app.models.visual_schemas import VisualPlan, finalize_brief
from app.services import (
    eve_cost_governor_service,
    eve_freshness_service,
    eve_qa_service,
    eve_routing_service,
    visual_image_service,
    visual_planner_service,
    visual_recipe_service,
    visual_registry_service,
    visual_retrieval_service,
    visual_video_service,
)
from app.services.provider_service import get_config
from app.services.visual_router_service import (
    DEFAULT_MIN_FIT, RouterFlags, build_ladder, generation_permitted, select_strategy,
)

logger = logging.getLogger(__name__)


# Each _try_* returns (vlo_id, qa_verdict). vlo_id None = this strategy
# produced nothing; qa_verdict None = EVE QA is off. A "rejected" candidate is
# saved blocked (for the audit trail) and the chain moves on; "needs_review"
# stops the chain and the plan waits for an admin (EVE Phase 2).
Outcome = tuple[str | None, str | None]
_NOTHING: Outcome = (None, None)


async def _review(**kwargs) -> "eve_qa_service.QAResult | None":
    if not eve_qa_service.enabled():
        return None
    return await eve_qa_service.review_candidate(**kwargs)


async def _record_review(vlo_id: str, result) -> None:
    if result is not None:
        await asyncio.to_thread(eve_qa_service.record_auto_result, vlo_id, result)


def _brief_id(plan: VisualPlan) -> str | None:
    """Written on new VLOs only while EVE routing is on (needs migration 029)."""
    return plan.briefId if eve_routing_service.routing_enabled() else None


async def _store_embedding(vlo_id: str | None, embedding: list[float] | None) -> None:
    if vlo_id and embedding is not None and eve_routing_service.own_asset_search_enabled():
        await asyncio.to_thread(eve_routing_service.store_embedding, vlo_id, embedding)


_VERDICT_RANK = {None: 0, "auto_approved": 0, "approved": 0, "needs_review": 1, "rejected": 2}

_REVISION_HINTS = {
    "text_artifacts": "no text, letters or numbers anywhere in the image",
    "misleading_labels": "no labels or captions",
    "anatomy_errors": "anatomically correct",
    "real_person_likeness": "no recognisable real person; generic figures only",
    "distressing": "calm and non-graphic",
}


def revised_prompt(brief: str, review) -> str:
    """Blueprint 4.3: one retry with the QA findings turned into constraints."""
    hints: list[str] = []
    for gate in review.gates:
        if gate.passed:
            continue
        flags = (gate.detail or {}).get("flags") or {}
        hints += [_REVISION_HINTS[k] for k, on in flags.items() if on and k in _REVISION_HINTS]
        if gate.gate == "vision_match" and gate.score is not None and not any(flags.values()):
            hints.append(f"show exactly this and nothing else: {brief}")
        if gate.gate == "safety":
            hints.append("simple, calm, child-friendly educational illustration")
    hints = list(dict.fromkeys(hints)) or ["simple, clear educational illustration"]
    return f"{brief}. Requirements: {'; '.join(hints)}."


async def _try_native_render(plan: VisualPlan, step_title: str, content: str, grade_band: str,
                             learning_objective: str) -> Outcome:
    if not (settings.VISUAL_NATIVE_RENDER_ENABLED and plan.visualPattern):
        return _NOTHING
    brief = plan.visualDescription or plan.concept.canonicalName

    async def attempt():
        recipe = await visual_recipe_service.generate_recipe(
            pattern=plan.visualPattern, step_title=step_title, content=content,
            visual_description=plan.visualDescription,
        )
        if recipe is None:
            return None, None
        review = await _review(kind="native", grade_band=grade_band, brief=brief, content=content, recipe=recipe)
        return recipe, review

    recipe, review = await attempt()
    if recipe is None:
        return _NOTHING
    # Blueprint 4.3: on QA failure retry once with a fresh recipe before
    # sending it to review.
    if review is not None and not review.servable:
        retry_recipe, retry_review = await attempt()
        if retry_recipe is not None and retry_review is not None and retry_review.servable:
            recipe, review = retry_recipe, retry_review

    verdict = review.verdict if review else None
    vlo_id = visual_registry_service.create_active_vlo(
        concept_key=plan.concept.conceptKey, learning_objective=learning_objective, grade_band=grade_band,
        modality=plan.recommendedModality, pedagogical_role=plan.pedagogicalRole,
        renderer_type=plan.visualPattern, recipe=recipe, version=visual_recipe_service.RECIPE_PROMPT_VERSION,
        qa_verdict=verdict, brief_id=_brief_id(plan),
    )
    await _record_review(vlo_id, review)
    return vlo_id, verdict


_RETRIEVAL_ALLOWED_GRADE_BANDS = ("adults", "all")


async def _try_retrieval(plan: VisualPlan, grade_band: str, learning_objective: str,
                         embedding: list[float] | None = None) -> Outcome:
    # Wikimedia Commons has no content-safety moderation (unlike e.g. Google
    # SafeSearch). Originally gated to "adults" only, but that's almost never
    # what a real journey is tagged as (age_group defaults to "all" and stays
    # there unless a learner explicitly narrows it) -- which made retrieval
    # unreachable in practice. Widened to "adults"/"all"; still excludes
    # "kids"/"teens", the two bands that specifically signal a young
    # audience. See visual_retrieval_service module docstring.
    if not (
        settings.VISUAL_RETRIEVAL_ENABLED
        and plan.conceptProperties.requiresRealWorldContext
        and grade_band in _RETRIEVAL_ALLOWED_GRADE_BANDS
    ):
        return _NOTHING
    # Only the sanitised brief leaves for the external search (blueprint 5.7).
    query = eve_routing_service.outbound_brief(plan)
    if not query:
        return _NOTHING
    candidate = await visual_retrieval_service.retrieve_licensed_asset(query, grade_band)
    if candidate is None:
        return _NOTHING
    asset = dict(
        asset_type="external_embed", external_url=candidate.external_url,
        source_type=candidate.license.source, source_name=candidate.license.source,
        license_type=candidate.license.license, license_url=candidate.license.license_url,
        attribution=candidate.license.attribution,
        commercial_use_allowed=candidate.license.commercial_use_allowed,
        modification_allowed=candidate.license.modification_allowed,
        width=candidate.width, height=candidate.height,
        cost_cents=0, ai_generated=False, track="A",
    )
    review = await _review(kind="retrieved", grade_band=grade_band, brief=query,
                           asset={**asset, "url": candidate.external_url})
    verdict = review.verdict if review else None
    vlo_id = visual_registry_service.create_active_vlo_with_asset(
        vlo=dict(
            concept_key=plan.concept.conceptKey, learning_objective=learning_objective, grade_band=grade_band,
            modality="retrieved_image", pedagogical_role=plan.pedagogicalRole, renderer_type=None, recipe={},
            qa_verdict=verdict, brief_id=_brief_id(plan),
        ),
        asset=asset,
    )
    await _record_review(vlo_id, review)
    if verdict != "rejected":
        await _store_embedding(vlo_id, embedding)
    return vlo_id, verdict


async def _try_image_generation(plan: VisualPlan, grade_band: str, learning_objective: str, uid: str | None,
                                embedding: list[float] | None = None, region: str | None = None) -> Outcome:
    # Labelled visuals never reach generation; the router already leaves T2
    # off their ladder, this is the belt to its braces.
    if not (settings.VISUAL_IMAGE_GENERATION_ENABLED and generation_permitted(plan)):
        return _NOTHING
    brief = eve_routing_service.outbound_brief(plan)
    if not brief:
        return _NOTHING
    # Learner allowance (free vs paid), one per request whatever the retries.
    if uid and eve_routing_service.routing_enabled():
        if not await asyncio.to_thread(eve_routing_service.consume_learner_t2, uid):
            logger.info("visual image generation skipped: learner T2 allowance used")
            return _NOTHING
    minor = grade_band in eve_qa_service.MINOR_BANDS

    async def attempt(prompt: str):
        result = await visual_image_service.generate_step_visual(prompt, uid, minor=minor, region=region)
        if result is None:
            return None, None, None
        asset = dict(
            asset_type="webp", external_url=result["url"],
            source_type="ai_generated", source_name=result["model"],
            license_type="generated", commercial_use_allowed=True, modification_allowed=True,
            file_size_bytes=result["size_bytes"],
            prompt_hash=result.get("prompt_hash"), model_version=result["model"],
            cost_cents=result.get("cost_cents"), ai_generated=True, track="A",
        )
        review = await _review(kind="generated", grade_band=grade_band, brief=brief,
                               asset={**asset, "url": result["url"], "size_bytes": result["size_bytes"]})
        return result, asset, review

    result, asset, review = await attempt(brief)
    if result is None:
        return _NOTHING
    if review is not None and not review.servable:
        retry = await attempt(revised_prompt(brief, review))
        if retry[0] is not None and _VERDICT_RANK[retry[2].verdict if retry[2] else None] <= _VERDICT_RANK[review.verdict]:
            result, asset, review = retry

    verdict = review.verdict if review else None
    vlo_id = visual_registry_service.create_active_vlo_with_asset(
        vlo=dict(
            concept_key=plan.concept.conceptKey, learning_objective=learning_objective, grade_band=grade_band,
            modality="generated_image", pedagogical_role=plan.pedagogicalRole, renderer_type=None, recipe={},
            qa_verdict=verdict, brief_id=_brief_id(plan),
        ),
        asset=asset,
    )
    await _record_review(vlo_id, review)
    if verdict != "rejected":
        await _store_embedding(vlo_id, embedding)
    return vlo_id, verdict


async def _try_video_generation(plan: VisualPlan, uid: str | None) -> Outcome:
    if not (settings.VISUAL_VIDEO_GENERATION_ENABLED and plan.generationAllowed
            and plan.recommendedModality == "generated_video"):
        return _NOTHING
    # Always None -- see visual_video_service module docstring (Phase 7
    # deliberately not implemented until demand is measured).
    return await visual_video_service.generate_step_video(plan.visualDescription, uid), None


async def _walk_ladder(ladder, plan: VisualPlan, step_title: str, content: str, grade_band: str,
                       learning_objective: str, uid: str | None, region: str | None):
    """Try each strategy cheapest tier first (EVE Phase 3). Before the first
    paid tier: own-asset similarity search, then brief dedup and an in-flight
    claim so concurrent steps asking for the same visual pay once.
    Returns (strategy, vlo dict or None, awaiting_review)."""
    embedding = None
    claimed = False
    checked_paid = False
    try:
        for option in ladder:
            if option.tier != "T0" and not checked_paid:
                checked_paid = True
                if eve_routing_service.own_asset_search_enabled():
                    embedding = await eve_routing_service.embed_brief(eve_routing_service.outbound_brief(plan))
                    if embedding is not None:
                        min_sim = float(eve_cost_governor_service.get_budget_config()
                                        .get("own_asset_min_similarity", 0.6))
                        candidates = await asyncio.to_thread(
                            eve_routing_service.find_similar_vlos, embedding, grade_band, min_sim)
                        brief = eve_routing_service.outbound_brief(plan)
                        for candidate in candidates:
                            if await eve_routing_service.verify_own_asset(candidate, brief, grade_band):
                                visual_registry_service.record_vlo_reuse(candidate["id"])
                                return "OWN_ASSET", {"id": candidate["id"]}, False
                if eve_routing_service.routing_enabled() and plan.briefId:
                    found = await asyncio.to_thread(eve_routing_service.find_vlo_by_brief, plan.briefId)
                    if found is None:
                        claimed = await asyncio.to_thread(eve_routing_service.claim_brief, plan.briefId)
                        if not claimed:
                            found = await eve_routing_service.wait_for_brief(plan.briefId)
                            if found is None:
                                # Someone else is still producing it: don't pay twice.
                                logger.info("visual brief %s in flight elsewhere; text only for now", plan.briefId)
                                return "TEXT_ONLY", None, False
                    if found is not None:
                        visual_registry_service.record_vlo_reuse(found["id"])
                        return "REUSE_VLO", {"id": found["id"]}, False

            if option.strategy == "NATIVE_RENDER":
                vlo_id, verdict = await _try_native_render(plan, step_title, content, grade_band, learning_objective)
            elif option.strategy == "RETRIEVE_LICENSED_ASSET":
                vlo_id, verdict = await _try_retrieval(plan, grade_band, learning_objective, embedding)
            elif option.strategy == "GENERATE_IMAGE":
                vlo_id, verdict = await _try_image_generation(plan, grade_band, learning_objective, uid,
                                                              embedding, region)
            else:  # GENERATE_VIDEO
                vlo_id, verdict = await _try_video_generation(plan, uid)
            if vlo_id and verdict != "rejected":
                return option.strategy, {"id": vlo_id}, verdict == "needs_review"
        return "TEXT_ONLY", None, False
    finally:
        if claimed:
            await asyncio.to_thread(eve_routing_service.release_brief, plan.briefId)


async def plan_visual_for_step(
    journey_id: str,
    step_id: str,
    step_title: str,
    content: str,
    learning_objective: str,
    age_group: str = "all",
    difficulty: str = "beginner",
    uid: str | None = None,
    region: str | None = None,
) -> dict:
    """Plan, route, and (when enabled) execute the visual for one journey step.

    Returns a dict of {status, strategy, plan_id, vlo_id} rather than raising
    — a visual failure must never make the lesson unreadable (spec section
    27). status is "skipped" when the feature is disabled or planning itself
    failed outright (belt-and-suspenders on top of the planner's own
    text-only fallback).
    """
    if not settings.VISUAL_INTELLIGENCE_ENABLED:
        return {"status": "skipped", "strategy": "NONE", "plan_id": None, "vlo_id": None}
    # EVE cost governor: a kill switch or a used-up Track A day stops new
    # planning (cached visuals keep being served). Always True while the
    # governor flag is off.
    if not await asyncio.to_thread(eve_cost_governor_service.track_open, "A"):
        logger.info("visual planning skipped for step %s/%s: EVE Track A closed", journey_id, step_id)
        return {"status": "skipped", "strategy": "NONE", "plan_id": None, "vlo_id": None}

    try:
        plan = await visual_planner_service.plan_visual(
            step_title=step_title,
            content=content,
            learning_objective=learning_objective,
            age_group=age_group,
            difficulty=difficulty,
        )

        grade_band = age_group
        finalize_brief(plan, grade_band)
        existing_vlo = None
        if plan.visualRequired:
            existing_vlo = visual_registry_service.find_reusable_vlo(
                concept_key=plan.concept.conceptKey,
                learning_objective=learning_objective,
                grade_band=grade_band,
                modality=plan.recommendedModality,
                min_version=visual_recipe_service.RECIPE_PROMPT_VERSION,
            )

        flags = RouterFlags(
            native_render_enabled=settings.VISUAL_NATIVE_RENDER_ENABLED,
            retrieval_enabled=settings.VISUAL_RETRIEVAL_ENABLED,
            image_generation_enabled=settings.VISUAL_IMAGE_GENERATION_ENABLED,
            video_generation_enabled=settings.VISUAL_VIDEO_GENERATION_ENABLED,
            extended_templates=settings.EVE_TEMPLATES_V2_ENABLED,
        )
        min_fit = DEFAULT_MIN_FIT
        if eve_routing_service.routing_enabled():
            min_fit = float(eve_cost_governor_service.get_budget_config().get("router_min_fit", DEFAULT_MIN_FIT))
        strategy = select_strategy(plan, existing_vlo, flags, min_fit)

        awaiting_review = False
        if existing_vlo is not None:
            visual_registry_service.record_vlo_reuse(existing_vlo["id"])
            awaiting_review = (eve_qa_service.enabled()
                               and not eve_qa_service.is_servable(existing_vlo.get("qa_verdict")))
        elif strategy != "TEXT_ONLY" and strategy != "NONE":
            strategy, existing_vlo, awaiting_review = await _walk_ladder(
                build_ladder(plan, flags, min_fit), plan, step_title, content, grade_band,
                learning_objective, uid, region,
            )

        if awaiting_review:
            execution_status = "queued"  # waits for an admin decision (EVE QA)
        else:
            execution_status = "ready" if existing_vlo else ("skipped" if strategy in ("NONE", "TEXT_ONLY") else "planned")

        plan_id = visual_registry_service.upsert_visual_plan(
            journey_id=journey_id,
            step_id=step_id,
            concept_key=plan.concept.conceptKey,
            plan=plan,
            planner_model=get_config("visual_planner")["model"],
            selected_strategy=strategy,
            execution_status=execution_status,
            vlo_id=existing_vlo["id"] if existing_vlo else None,
            planner_prompt_version=visual_planner_service.prompt_version(),
        )
        # EVE Phase 5: remember which tracked facts this visual shows, so a
        # changed fact takes down only its dependants. No-op while freshness is off.
        if existing_vlo and eve_freshness_service.enabled():
            await asyncio.to_thread(
                eve_freshness_service.link_vlo, str(existing_vlo["id"]),
                list(plan.sourceFacts or []) + [plan.visualDescription or ""],
            )

        return {
            "status": "planned",
            "strategy": strategy,
            "plan_id": plan_id,
            "vlo_id": existing_vlo["id"] if existing_vlo else None,
        }
    except Exception:
        logger.exception("visual orchestration failed for step %s/%s", journey_id, step_id)
        return {"status": "skipped", "strategy": "NONE", "plan_id": None, "vlo_id": None}
