"""EVE Phase 3 routing (plans/eve-visual-engine): brief fields, fit-scored
ladder, factual rule, outbound sanitising, provider admission, own-asset
search, brief dedup/claims, learner quota, revised-prompt retry, and the
canary test that no learner text or uid reaches an external visual provider."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.config import settings
from app.models.visual_schemas import ConceptProperties, VisualConcept, VisualPlan, finalize_brief
from app.services import eve_qa_service as qa
from app.services import eve_routing_service as routing
from app.services import visual_orchestrator_service as orch
from app.services.visual_planner_service import _normalize_plan_data
from app.services.visual_router_service import RouterFlags, build_ladder, capability_fit, select_strategy

ORCH = "app.services.visual_orchestrator_service"
REAL_EMBED_BRIEF = routing.embed_brief
ALL_ON = RouterFlags(True, True, True, True)


def _plan(**overrides) -> VisualPlan:
    defaults = dict(
        visualRequired=True,
        concept=VisualConcept(canonicalName="Aurora", conceptKey="aurora"),
        learningObjective="what an aurora looks like", pedagogicalRole="explain",
        conceptProperties=ConceptProperties(requiresRealWorldContext=True),
        recommendedModality="retrieved_image", visualPattern=None,
        visualDescription="green aurora over a snowy forest at night", generationAllowed=False,
    )
    defaults.update(overrides)
    return VisualPlan(**defaults)


class TestBrief:
    def test_factual_is_the_safe_default(self):
        assert _plan().factual is True

    def test_brief_id_is_stable_and_audience_specific(self):
        a = finalize_brief(_plan(), "adults").briefId
        assert a == finalize_brief(_plan(), "adults").briefId
        assert a != finalize_brief(_plan(), "kids").briefId
        assert a != finalize_brief(_plan(visualDescription="red aurora"), "adults").briefId
        assert finalize_brief(_plan(), "kids").safety == "minor"
        assert finalize_brief(_plan(), "adults").safety == "general"

    def test_model_cannot_set_code_owned_fields(self):
        data = _normalize_plan_data({"briefId": "x", "safety": "general", "freshnessEpoch": 9,
                                     "aspect": "21:9", "factual": "maybe"})
        assert "briefId" not in data and "safety" not in data and "freshnessEpoch" not in data
        assert "aspect" not in data and data["factual"] is True

    def test_source_facts_are_trimmed(self):
        plan = _plan(sourceFacts=["x" * 500] + [f"f{i}" for i in range(20)] + ["  "])
        assert len(plan.sourceFacts) == 8 and len(plan.sourceFacts[0]) == 200


class TestLadder:
    def test_labelled_brief_never_reaches_generation(self):
        plan = _plan(generationAllowed=True, recommendedModality="generated_image", textOverlay=True)
        assert [o.strategy for o in build_ladder(plan, ALL_ON)] == ["RETRIEVE_LICENSED_ASSET"]

    def test_factual_text_free_brief_reaches_generation(self):
        # 2026-12-12: generated pictures are text-free, so a factual lesson may get one.
        plan = _plan(generationAllowed=True, recommendedModality="retrieved_image", factual=True)
        assert [(o.strategy, o.tier) for o in build_ladder(plan, ALL_ON)] == [
            ("RETRIEVE_LICENSED_ASSET", "T1"), ("GENERATE_IMAGE", "T2")]

    def test_requested_illustration_skips_the_photo_search(self):
        plan = _plan(generationAllowed=True, recommendedModality="generated_image", factual=True)
        assert [o.strategy for o in build_ladder(plan, ALL_ON)] == ["GENERATE_IMAGE"]

    def test_generation_needs_the_planner_to_allow_it(self):
        plan = _plan(generationAllowed=False, recommendedModality="generated_image")
        assert "GENERATE_IMAGE" not in [o.strategy for o in build_ladder(plan, ALL_ON)]

    def test_diagram_still_wins_over_a_picture(self):
        plan = _plan(generationAllowed=True, visualPattern="process_flow",
                     conceptProperties=ConceptProperties(requiresRealWorldContext=False),
                     recommendedModality="native_diagram")
        assert build_ladder(plan, ALL_ON)[0].strategy == "NATIVE_RENDER"

    def test_illustrative_brief_escalates_t1_then_t2(self):
        plan = _plan(generationAllowed=True, factual=False)
        ladder = build_ladder(plan, ALL_ON)
        assert [(o.strategy, o.tier) for o in ladder] == [("RETRIEVE_LICENSED_ASSET", "T1"), ("GENERATE_IMAGE", "T2")]

    def test_appearance_brief_drops_the_diagram(self):
        plan = _plan(visualPattern="process_flow")
        assert capability_fit(plan, "NATIVE_RENDER") == 0.3
        assert select_strategy(plan, None, ALL_ON) == "RETRIEVE_LICENSED_ASSET"

    def test_process_brief_stays_t0(self):
        plan = _plan(conceptProperties=ConceptProperties(requiresMotion=True), recommendedModality="native_diagram",
                     visualPattern="cycle")
        assert [o.strategy for o in build_ladder(plan, ALL_ON)] == ["NATIVE_RENDER"]

    def test_min_fit_is_a_knob(self):
        plan = _plan(visualPattern="process_flow")
        assert [o.strategy for o in build_ladder(plan, ALL_ON, min_fit=0.2)][0] == "NATIVE_RENDER"
        assert build_ladder(plan, ALL_ON, min_fit=0.95) == []


class TestSanitising:
    def test_contact_details_and_links_are_stripped(self):
        text = "Aurora by jane.doe@mail.com see https://x.io/a or www.y.com call +44 20 7946 0958 @janedoe"
        assert routing.sanitize_outbound(text) == "Aurora by see or call"

    def test_length_is_capped(self):
        assert len(routing.sanitize_outbound("a" * 2000)) == routing.OUTBOUND_MAX_CHARS


class TestProviderAdmission:
    @pytest.mark.parametrize("provider,region,minor,ok", [
        ("openai", None, True, True),
        ("openai", "DE", True, True),
        ("gemini_free", "US", False, True),
        ("gemini_free", "DE", False, False),     # EEA
        ("gemini_free", "NO", False, False),     # EEA, not EU
        ("gemini_free", "CH", False, False),
        ("gemini_free", "GB", False, False),
        ("gemini_free", None, False, False),     # unknown region fails closed
        ("gemini_free", "US", True, False),      # minors never
        ("some_new_api", "US", False, False),    # unknown provider
    ])
    def test_matrix(self, provider, region, minor, ok):
        assert routing.provider_allowed(provider, region, minor) is ok

    @pytest.mark.asyncio
    async def test_image_service_refuses_an_unadmitted_provider(self, monkeypatch):
        from app.services import visual_image_service as vis
        monkeypatch.setattr(vis, "images_enabled", lambda: True)
        monkeypatch.setattr(vis, "get_config", lambda t: {"provider": "gemini_free", "model": "m"})
        gen = AsyncMock()
        monkeypatch.setattr(vis, "generate_visual_image", gen)
        assert await vis.generate_step_visual("a fox", None, minor=False, region="FR") is None
        gen.assert_not_called()


class TestRevisedPrompt:
    def test_flags_become_constraints(self):
        review = qa.QAResult("needs_review", [qa.GateResult(
            "vision_match", False, score=0.9, detail={"flags": {"text_artifacts": True, "anatomy_errors": True}})])
        prompt = orch.revised_prompt("a heart", review)
        assert prompt.startswith("a heart. Requirements: ")
        assert "no text, letters or numbers" in prompt and "anatomically correct" in prompt

    def test_low_alignment_restates_the_brief(self):
        review = qa.QAResult("needs_review", [qa.GateResult("vision_match", False, score=0.3, detail={"flags": {}})])
        assert "show exactly this and nothing else: a heart" in orch.revised_prompt("a heart", review)


# ── Orchestrator ladder ──────────────────────────────────────────────────────

@pytest.fixture
def eve(monkeypatch):
    for flag in ("VISUAL_INTELLIGENCE_ENABLED", "VISUAL_RETRIEVAL_ENABLED", "VISUAL_IMAGE_GENERATION_ENABLED",
                 "EVE_ROUTING_ENABLED", "EVE_OWN_ASSET_SEARCH_ENABLED"):
        monkeypatch.setattr(settings, flag, True)
    for flag in ("VISUAL_NATIVE_RENDER_ENABLED", "EVE_QA_ENABLED", "VISUAL_VIDEO_GENERATION_ENABLED"):
        monkeypatch.setattr(settings, flag, False)
    monkeypatch.setattr(orch.eve_cost_governor_service, "track_open", lambda t: True)
    monkeypatch.setattr(orch.eve_cost_governor_service, "get_budget_config",
                        lambda: {"router_min_fit": 0.5, "own_asset_min_similarity": 0.6})
    m = MagicMock()
    m.embed = AsyncMock(return_value=[0.1] * 4)
    m.similar = MagicMock(return_value=[])
    m.verify = AsyncMock(return_value=True)
    m.by_brief = MagicMock(return_value=None)
    m.claim = MagicMock(return_value=True)
    m.release = MagicMock()
    m.wait = AsyncMock(return_value=None)
    m.quota = MagicMock(return_value=True)
    m.store = MagicMock()
    monkeypatch.setattr(routing, "embed_brief", m.embed)
    monkeypatch.setattr(routing, "find_similar_vlos", m.similar)
    monkeypatch.setattr(routing, "verify_own_asset", m.verify)
    monkeypatch.setattr(routing, "find_vlo_by_brief", m.by_brief)
    monkeypatch.setattr(routing, "claim_brief", m.claim)
    monkeypatch.setattr(routing, "release_brief", m.release)
    monkeypatch.setattr(routing, "wait_for_brief", m.wait)
    monkeypatch.setattr(routing, "consume_learner_t2", m.quota)
    monkeypatch.setattr(routing, "store_embedding", m.store)
    return m


async def _run(plan, uid="u1", grade="adults", **kw):
    with (
        patch(f"{ORCH}.visual_planner_service.plan_visual", new=AsyncMock(return_value=plan)),
        patch(f"{ORCH}.visual_registry_service.find_reusable_vlo", return_value=None),
        patch(f"{ORCH}.visual_registry_service.record_vlo_reuse"),
        patch(f"{ORCH}.visual_registry_service.upsert_visual_plan", return_value="plan-1") as upsert,
        patch(f"{ORCH}.get_config", return_value={"model": "m"}),
    ):
        result = await orch.plan_visual_for_step(journey_id="j1", step_id="s1", step_title=kw.get("title", "Aurora"),
                                                 content=kw.get("content", "c"), learning_objective="o",
                                                 age_group=grade, uid=uid)
    return result, upsert


def _candidate():
    c = MagicMock(external_url="https://x/aurora.jpg", width=800, height=600)
    c.license = MagicMock(source="wikimedia_commons", license="CC BY", license_url="https://l",
                          attribution="a", commercial_use_allowed=True, modification_allowed=True)
    return c


class TestWalkLadder:
    @pytest.mark.asyncio
    async def test_own_asset_hit_spends_nothing(self, eve):
        eve.similar.return_value = [{"id": "vlo-own", "similarity": 0.93}]
        retrieve = AsyncMock()
        with patch(f"{ORCH}.visual_retrieval_service.retrieve_licensed_asset", new=retrieve):
            result, upsert = await _run(_plan())
        assert result["strategy"] == "OWN_ASSET" and result["vlo_id"] == "vlo-own"
        assert upsert.call_args.kwargs["execution_status"] == "ready"
        retrieve.assert_not_called()
        eve.claim.assert_not_called()

    @pytest.mark.asyncio
    async def test_similar_but_wrong_image_is_not_reused(self, eve):
        # Red vs white blood cell: close embeddings, the vision check says no.
        eve.similar.return_value = [{"id": "white-cell", "similarity": 0.82}, {"id": "other", "similarity": 0.7}]
        eve.verify.side_effect = [False, True]
        result, _ = await _run(_plan())
        assert result["strategy"] == "OWN_ASSET" and result["vlo_id"] == "other"
        assert eve.verify.await_count == 2

    @pytest.mark.asyncio
    async def test_no_verified_candidate_goes_on_to_retrieval(self, eve):
        eve.similar.return_value = [{"id": "white-cell", "similarity": 0.82}]
        eve.verify.return_value = False
        with patch(f"{ORCH}.visual_retrieval_service.retrieve_licensed_asset", new=AsyncMock(return_value=None)) as r:
            await _run(_plan())
        r.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_verify_uses_the_vision_gate_against_the_new_brief(self, monkeypatch):
        gate = AsyncMock(return_value=qa.GateResult("vision_match", False, score=0.2))
        monkeypatch.setattr(qa, "vision_gate", gate)
        monkeypatch.setattr(routing.governor, "get_budget_config", lambda: {})
        ok = await routing.verify_own_asset({"modality": "retrieved_image", "asset_url": "https://x/w.jpg"},
                                            "a red blood cell", "kids")
        assert ok is False
        args, kwargs = gate.call_args
        assert args[:4] == ("retrieved", "https://x/w.jpg", "a red blood cell", "kids") and kwargs["minor"] is True

    @pytest.mark.asyncio
    async def test_same_brief_already_made_is_reused(self, eve):
        eve.by_brief.return_value = {"id": "vlo-brief"}
        result, _ = await _run(_plan())
        assert result["strategy"] == "REUSE_VLO" and result["vlo_id"] == "vlo-brief"
        eve.claim.assert_not_called()

    @pytest.mark.asyncio
    async def test_brief_in_flight_elsewhere_does_not_pay_twice(self, eve):
        eve.claim.return_value = False
        retrieve = AsyncMock()
        with patch(f"{ORCH}.visual_retrieval_service.retrieve_licensed_asset", new=retrieve):
            result, upsert = await _run(_plan())
        assert result["strategy"] == "TEXT_ONLY"
        retrieve.assert_not_called()
        eve.release.assert_not_called()

    @pytest.mark.asyncio
    async def test_waiting_for_the_other_producer_reuses_its_result(self, eve):
        eve.claim.return_value = False
        eve.wait.return_value = {"id": "vlo-other"}
        result, _ = await _run(_plan())
        assert result["strategy"] == "REUSE_VLO" and result["vlo_id"] == "vlo-other"

    @pytest.mark.asyncio
    async def test_claim_is_released_and_embedding_stored(self, eve):
        with (
            patch(f"{ORCH}.visual_retrieval_service.retrieve_licensed_asset", new=AsyncMock(return_value=_candidate())),
            patch(f"{ORCH}.visual_registry_service.create_active_vlo_with_asset", return_value="vlo-new") as create,
        ):
            result, _ = await _run(_plan())
        assert result["strategy"] == "RETRIEVE_LICENSED_ASSET"
        assert create.call_args.kwargs["vlo"]["brief_id"] == finalize_brief(_plan(), "adults").briefId
        eve.claim.assert_called_once()
        eve.release.assert_called_once()
        eve.store.assert_called_once_with("vlo-new", [0.1] * 4)

    @pytest.mark.asyncio
    async def test_release_happens_even_when_a_strategy_raises(self, eve):
        with patch(f"{ORCH}.visual_retrieval_service.retrieve_licensed_asset", new=AsyncMock(side_effect=RuntimeError)):
            result, _ = await _run(_plan())
        assert result["status"] == "skipped"
        eve.release.assert_called_once()

    @pytest.mark.asyncio
    async def test_routing_off_skips_db_steps_and_brief_column(self, eve, monkeypatch):
        monkeypatch.setattr(settings, "EVE_ROUTING_ENABLED", False)
        monkeypatch.setattr(settings, "EVE_OWN_ASSET_SEARCH_ENABLED", False)
        with (
            patch(f"{ORCH}.visual_retrieval_service.retrieve_licensed_asset", new=AsyncMock(return_value=_candidate())),
            patch(f"{ORCH}.visual_registry_service.create_active_vlo_with_asset", return_value="v") as create,
        ):
            await _run(_plan())
        assert create.call_args.kwargs["vlo"]["brief_id"] is None
        eve.embed.assert_not_called()
        eve.claim.assert_not_called()

    @pytest.mark.asyncio
    async def test_labelled_plan_never_generates(self, eve, monkeypatch):
        monkeypatch.setattr(settings, "VISUAL_RETRIEVAL_ENABLED", False)
        gen = AsyncMock()
        with patch(f"{ORCH}.visual_image_service.generate_step_visual", new=gen):
            result, _ = await _run(_plan(generationAllowed=True, recommendedModality="generated_image", textOverlay=True))
        assert result["strategy"] == "TEXT_ONLY"
        gen.assert_not_called()
        # Even called directly, the helper refuses.
        assert await orch._try_image_generation(_plan(generationAllowed=True, textOverlay=True), "adults", "o", "u1") == (None, None)

    @pytest.mark.asyncio
    async def test_learner_without_allowance_gets_no_generation(self, eve, monkeypatch):
        monkeypatch.setattr(settings, "VISUAL_RETRIEVAL_ENABLED", False)
        eve.quota.return_value = False
        gen = AsyncMock()
        with patch(f"{ORCH}.visual_image_service.generate_step_visual", new=gen):
            result, _ = await _run(_plan(generationAllowed=True, factual=False))
        assert result["strategy"] == "TEXT_ONLY"
        gen.assert_not_called()

    @pytest.mark.asyncio
    async def test_revised_prompt_retry_is_used_when_better(self, eve, monkeypatch):
        monkeypatch.setattr(settings, "VISUAL_RETRIEVAL_ENABLED", False)
        monkeypatch.setattr(settings, "EVE_QA_ENABLED", True)
        monkeypatch.setattr(qa, "record_auto_result", MagicMock())
        img = {"url": "https://s/a.webp", "model": "m", "size_bytes": 40000, "cost_cents": 0.5, "prompt_hash": "h"}
        gen = AsyncMock(side_effect=[img, {**img, "url": "https://s/b.webp"}])
        bad = qa.QAResult("needs_review", [qa.GateResult("vision_match", False, score=0.9,
                                                         detail={"flags": {"text_artifacts": True}})])
        good = qa.QAResult("auto_approved", [qa.GateResult("vision_match", True)])
        with (
            patch(f"{ORCH}.visual_image_service.generate_step_visual", new=gen),
            patch(f"{ORCH}.eve_qa_service.review_candidate", new=AsyncMock(side_effect=[bad, good])),
            patch(f"{ORCH}.visual_registry_service.create_active_vlo_with_asset", return_value="vlo-g") as create,
        ):
            result, upsert = await _run(_plan(generationAllowed=True, factual=False))
        assert result["strategy"] == "GENERATE_IMAGE"
        assert "no text, letters or numbers" in gen.call_args_list[1].args[0]
        assert create.call_args.kwargs["asset"]["external_url"] == "https://s/b.webp"
        assert create.call_args.kwargs["vlo"]["qa_verdict"] == "auto_approved"
        eve.quota.assert_called_once()
        assert upsert.call_args.kwargs["execution_status"] == "ready"


class TestCanary:
    """No learner text, contact detail or uid reaches an external visual
    provider: retrieval search, embeddings, the image model (blueprint 5.7)."""

    LEARNER = "CANARY-LEARNER-7731"
    EMAIL = "canary.kid@example.com"
    UID = "prof_canary_uid_42"

    @pytest.mark.asyncio
    async def test_only_the_sanitised_brief_goes_out(self, eve, monkeypatch):
        from app.services import provider_service, visual_image_service as vis
        sent: list = []

        async def fake_embed(interaction_type, text):
            sent.append(("embed", text))
            return [0.1] * 4, 3

        async def fake_image(prompt):
            sent.append(("image", prompt))
            return b"x" * 40000, "gpt-image-1-mini", "image/webp"

        async def fake_retrieve(query, grade_band):
            sent.append(("retrieve", query))
            return None

        # The real embed_brief (the fixture mocks it), down to provider_service.
        monkeypatch.setattr(routing, "embed_brief", REAL_EMBED_BRIEF)
        monkeypatch.setattr(provider_service, "embed", fake_embed)
        monkeypatch.setattr(vis, "generate_visual_image", fake_image)
        monkeypatch.setattr(vis, "images_enabled", lambda: True)
        monkeypatch.setattr(vis, "upload_visual_image", AsyncMock(return_value="https://s/x.webp"))
        monkeypatch.setattr(vis, "get_config", lambda t: {"provider": "openai", "model": "gpt-image-1-mini"})
        monkeypatch.setattr("app.services.subscription_service.check_budget", lambda uid: (True, ""))
        monkeypatch.setattr("app.services.subscription_service.record_image_usage", lambda *a, **k: None)

        plan = _plan(generationAllowed=True, factual=False,
                     visualDescription=f"green aurora, made for {self.EMAIL}, see https://evil.example/x")
        with (
            patch(f"{ORCH}.visual_retrieval_service.retrieve_licensed_asset", new=fake_retrieve),
            patch(f"{ORCH}.visual_registry_service.create_active_vlo_with_asset", return_value="v"),
        ):
            result, _ = await _run(plan, uid=self.UID, title=f"Aurora {self.LEARNER}",
                                   content=f"My question was: {self.LEARNER} {self.EMAIL}")
        assert result["strategy"] == "GENERATE_IMAGE"
        assert {kind for kind, _ in sent} == {"embed", "retrieve", "image"}
        for kind, text in sent:
            for canary in (self.LEARNER, self.EMAIL, self.UID, "evil.example"):
                assert canary not in text, f"{canary} reached {kind}"
            assert text.startswith("green aurora")


class TestAdminRouting:
    @pytest.fixture
    def client(self):
        from fastapi.testclient import TestClient

        from app.core.auth import get_admin_user
        from app.main import app
        app.dependency_overrides[get_admin_user] = lambda: "admin-1"
        yield TestClient(app)
        app.dependency_overrides.clear()

    def test_stats(self, client, monkeypatch):
        monkeypatch.setattr(routing, "routing_stats", lambda days: {"days": days, "t0_t1_share_pct": 80.0})
        assert client.get("/api/v1/admin/eve/routing/stats?days=7").json() == {"days": 7, "t0_t1_share_pct": 80.0}

    @pytest.mark.parametrize("key", ["router_min_fit", "own_asset_min_similarity"])
    def test_zero_one_knobs(self, client, key):
        assert client.put(f"/api/v1/admin/eve/config/{key}", json={"value": 1.5}).status_code == 422
