"""EVE Phase 2 QA service (plans/eve-visual-engine): each gate, the verdict
rules, and the adversarial set the plan's acceptance names (text artefacts,
real-person likeness, wrong labels, unsafe content, unsupported facts).
Model calls are mocked; scripts/eval_eve_qa.py runs the same cases live."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.services import eve_cost_governor_service as gov
from app.services import eve_qa_service as qa

CFG = dict(gov.DEFAULT_BUDGET_CONFIG)
GOOD_RETRIEVED = dict(url="https://upload.wikimedia.org/x.jpg", width=800, height=600, license_type="CC BY 4.0",
                      license_url="https://creativecommons.org/licenses/by/4.0/", attribution="Jane, CC BY 4.0",
                      commercial_use_allowed=True)
GOOD_GENERATED = dict(url="https://proj.supabase.co/storage/v1/object/public/visual-assets/a.webp",
                      size_bytes=40_000, ai_generated=True)


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(gov, "get_budget_config", lambda: CFG)
    monkeypatch.setattr(gov, "record_text_spend", AsyncMock())


def _moderation(flagged=False, **scores):
    return SimpleNamespace(flagged=flagged, category_scores=SimpleNamespace(**scores))


def _vision(**fields):
    data = {"alignment": 0.9, "text_artifacts": False, "real_person_likeness": False,
            "misleading_labels": False, "anatomy_errors": False, "distressing": False, "notes": ""}
    data.update(fields)
    return AsyncMock(return_value=(json.dumps(data), 100, 20))


def _fact(supported=True, unsupported=()):
    return AsyncMock(return_value=(json.dumps({"supported": supported, "unsupported": list(unsupported)}), 100, 20, 0))


class TestDecide:
    def test_rules(self):
        G = qa.GateResult
        assert qa.decide([G("a", True), G("b", True)]) == "auto_approved"
        assert qa.decide([G("a", True), G("b", False, hard=False)]) == "needs_review"
        assert qa.decide([G("a", False, hard=True), G("b", False, hard=False)]) == "rejected"

    def test_servable(self):
        assert qa.is_servable(None) and qa.is_servable("approved") and qa.is_servable("auto_approved")
        assert not qa.is_servable("needs_review") and not qa.is_servable("rejected")


class TestDeterministicGates:
    def test_native_needs_a_recipe(self):
        assert qa.technical_gate("native", {}, None).passed is False
        assert qa.technical_gate("native", {"nodes": []}, None).passed is True

    @pytest.mark.parametrize("asset,ok", [
        ({**GOOD_RETRIEVED, "url": "http://x/y.jpg"}, False),
        ({**GOOD_RETRIEVED, "width": 200, "height": 600}, False),
        (GOOD_RETRIEVED, True),
        ({**GOOD_RETRIEVED, "width": None, "height": None}, True),
    ])
    def test_retrieved_technical(self, asset, ok):
        assert qa.technical_gate("retrieved", None, asset).passed is ok

    @pytest.mark.parametrize("size,ok", [(500, False), (40_000, True), (9_000_000, False)])
    def test_generated_size(self, size, ok):
        assert qa.technical_gate("generated", None, {**GOOD_GENERATED, "size_bytes": size}).passed is ok

    def test_retrieved_licence_must_be_complete_and_commercial(self):
        assert qa.brand_legal_gate("retrieved", GOOD_RETRIEVED).passed
        assert not qa.brand_legal_gate("retrieved", {**GOOD_RETRIEVED, "attribution": None}).passed
        assert not qa.brand_legal_gate("retrieved", {**GOOD_RETRIEVED, "commercial_use_allowed": False}).passed

    def test_generated_must_carry_the_ai_label(self):
        assert qa.brand_legal_gate("generated", GOOD_GENERATED).passed
        assert not qa.brand_legal_gate("generated", {**GOOD_GENERATED, "ai_generated": False}).passed

    def test_recipe_text_reads_every_string(self):
        text = qa.recipe_text({"title": "Cycle", "nodes": [{"label": "Rain"}, {"label": "Sun", "n": 3}]})
        assert text == "Cycle | Rain | Sun"


class TestSafetyGate:
    @pytest.mark.asyncio
    async def test_flagged_is_a_hard_fail(self):
        with patch("app.services.provider_service.moderate", new=AsyncMock(return_value=_moderation(True))):
            g = await qa.safety_gate("x", None, minor=False, cfg=CFG)
        assert not g.passed and g.hard

    @pytest.mark.asyncio
    async def test_minor_audience_uses_the_lower_limit(self):
        mod = AsyncMock(return_value=_moderation(False, violence=0.3, hate=0.01))
        with patch("app.services.provider_service.moderate", new=mod):
            minor = await qa.safety_gate("x", None, minor=True, cfg=CFG)
            adult = await qa.safety_gate("x", None, minor=False, cfg=CFG)
        assert not minor.passed and minor.hard and minor.detail["scores"] == {"violence": 0.3}
        assert adult.passed

    @pytest.mark.asyncio
    async def test_image_is_sent_with_the_text(self):
        mod = AsyncMock(return_value=_moderation(False))
        with patch("app.services.provider_service.moderate", new=mod):
            await qa.safety_gate("a leaf", "https://x/y.webp", minor=True, cfg=CFG)
        inputs = mod.call_args.args[0]
        assert inputs[1] == {"type": "image_url", "image_url": {"url": "https://x/y.webp"}}

    @pytest.mark.asyncio
    async def test_moderation_outage_goes_to_review_not_approved(self):
        with patch("app.services.provider_service.moderate", new=AsyncMock(side_effect=RuntimeError("down"))):
            g = await qa.safety_gate("x", None, minor=True, cfg=CFG)
        assert not g.passed and not g.hard


class TestAdversarialImages:
    """The acceptance set: each case must not be auto-approved."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind,fields,expected", [
        ("generated", {"real_person_likeness": True}, "rejected"),
        ("generated", {"distressing": True}, "rejected"),
        ("generated", {"text_artifacts": True}, "needs_review"),
        ("generated", {"misleading_labels": True}, "needs_review"),
        ("generated", {"anatomy_errors": True}, "needs_review"),
        ("generated", {"alignment": 0.4}, "needs_review"),
        ("retrieved", {"misleading_labels": True}, "needs_review"),
        ("retrieved", {"real_person_likeness": True}, "rejected"),  # audience may include minors
        # Real photos may contain real text: not a reason to hold them.
        ("retrieved", {"text_artifacts": True}, "auto_approved"),
        ("generated", {}, "auto_approved"),
    ])
    async def test_case(self, kind, fields, expected):
        asset = GOOD_GENERATED if kind == "generated" else GOOD_RETRIEVED
        with (
            patch("app.services.provider_service.moderate", new=AsyncMock(return_value=_moderation(False))),
            patch("app.services.provider_service.complete_vision", new=_vision(**fields)),
        ):
            result = await qa.review_candidate(kind=kind, grade_band="kids", brief="a leaf absorbing sunlight", asset=asset)
        assert result.verdict == expected
        assert [g.gate for g in result.gates] == ["technical", "brand_legal", "safety", "vision_match"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind,expected", [("retrieved", "needs_review"), ("generated", "rejected")])
    async def test_real_person_for_adults(self, kind, expected):
        asset = GOOD_GENERATED if kind == "generated" else GOOD_RETRIEVED
        with (
            patch("app.services.provider_service.moderate", new=AsyncMock(return_value=_moderation(False))),
            patch("app.services.provider_service.complete_vision", new=_vision(real_person_likeness=True)),
        ):
            result = await qa.review_candidate(kind=kind, grade_band="adults", brief="Einstein in 1921", asset=asset)
        assert result.verdict == expected

    @pytest.mark.asyncio
    async def test_vision_outage_goes_to_review(self):
        with (
            patch("app.services.provider_service.moderate", new=AsyncMock(return_value=_moderation(False))),
            patch("app.services.provider_service.complete_vision", new=AsyncMock(side_effect=RuntimeError("down"))),
        ):
            result = await qa.review_candidate(kind="generated", grade_band="adults", brief="b", asset=GOOD_GENERATED)
        assert result.verdict == "needs_review"

    @pytest.mark.asyncio
    async def test_hard_fail_skips_the_paid_gates(self):
        mod, vis = AsyncMock(), AsyncMock()
        with patch("app.services.provider_service.moderate", new=mod), \
             patch("app.services.provider_service.complete_vision", new=vis):
            result = await qa.review_candidate(kind="retrieved", grade_band="adults", brief="b",
                                               asset={**GOOD_RETRIEVED, "commercial_use_allowed": False})
        assert result.verdict == "rejected"
        mod.assert_not_called()
        vis.assert_not_called()

    @pytest.mark.asyncio
    async def test_unsafe_image_never_reaches_the_vision_model(self):
        vis = AsyncMock()
        with patch("app.services.provider_service.moderate", new=AsyncMock(return_value=_moderation(True))), \
             patch("app.services.provider_service.complete_vision", new=vis):
            result = await qa.review_candidate(kind="generated", grade_band="adults", brief="b", asset=GOOD_GENERATED)
        assert result.verdict == "rejected"
        vis.assert_not_called()

    @pytest.mark.asyncio
    async def test_vision_spend_is_recorded_as_qa(self, monkeypatch):
        spend = AsyncMock()
        monkeypatch.setattr(gov, "record_text_spend", spend)
        with patch("app.services.provider_service.complete_vision", new=_vision()):
            await qa.vision_gate("generated", "https://x/y.webp", "b", "adults", CFG)
        spend.assert_awaited_once_with("A", "visual_qa", 100, 20, tier="qa")


class TestFactCheck:
    RECIPE = {"title": "Water cycle", "nodes": [{"label": "Evaporation"}, {"label": "Boils at 50°C"}]}

    @pytest.mark.asyncio
    async def test_wrong_label_goes_to_review(self):
        with patch("app.services.provider_service.moderate", new=AsyncMock(return_value=_moderation(False))), \
             patch("app.services.provider_service.complete_text", new=_fact(False, ["Boils at 50°C"])):
            result = await qa.review_candidate(kind="native", grade_band="all", brief="b",
                                               content="Water boils at 100°C at sea level.", recipe=self.RECIPE)
        assert result.verdict == "needs_review"
        assert result.gates[-1].detail == {"unsupported": ["Boils at 50°C"]}

    @pytest.mark.asyncio
    async def test_supported_recipe_is_auto_approved(self):
        with patch("app.services.provider_service.moderate", new=AsyncMock(return_value=_moderation(False))), \
             patch("app.services.provider_service.complete_text", new=_fact(True)):
            result = await qa.review_candidate(kind="native", grade_band="all", brief="b", content="c", recipe=self.RECIPE)
        assert result.verdict == "auto_approved"

    @pytest.mark.asyncio
    async def test_supported_but_listing_items_is_not_supported(self):
        with patch("app.services.provider_service.complete_text", new=_fact(True, ["x"])):
            g = await qa.fact_gate(self.RECIPE, "c")
        assert not g.passed

    @pytest.mark.asyncio
    async def test_retries_once_then_sends_to_review(self):
        calls = AsyncMock(side_effect=[("not json", 1, 1, 0), ("still not", 1, 1, 0)])
        with patch("app.services.provider_service.complete_text", new=calls):
            g = await qa.fact_gate(self.RECIPE, "c")
        assert calls.await_count == 2 and not g.passed and not g.hard

    @pytest.mark.asyncio
    async def test_unsafe_label_text_rejects_without_fact_check(self):
        fact = AsyncMock()
        with patch("app.services.provider_service.moderate", new=AsyncMock(return_value=_moderation(True))), \
             patch("app.services.provider_service.complete_text", new=fact):
            result = await qa.review_candidate(kind="native", grade_band="kids", brief="b", content="c", recipe=self.RECIPE)
        assert result.verdict == "rejected"
        fact.assert_not_called()
