"""EVE Phase 2 wiring (plans/eve-visual-engine): QA inside the orchestrator's
strategy chain, the serving gate, the learner report endpoint and the admin
queue endpoints."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.config import settings
from app.models.visual_schemas import ConceptProperties, VisualConcept, VisualPlan
from app.services import eve_qa_service as qa
from app.services import visual_orchestrator_service as orch

ORCH = "app.services.visual_orchestrator_service"


def _plan(**overrides) -> VisualPlan:
    defaults = dict(
        visualRequired=True,
        concept=VisualConcept(canonicalName="Water cycle", conceptKey="water-cycle"),
        learningObjective="o", pedagogicalRole="explain",
        conceptProperties=ConceptProperties(requiresRealWorldContext=True),
        recommendedModality="native_diagram", visualPattern="cycle",
        visualDescription="the water cycle", generationAllowed=False,
    )
    defaults.update(overrides)
    return VisualPlan(**defaults)


def _result(verdict):
    return qa.QAResult(verdict, [qa.GateResult("fact_check", verdict != "needs_review")])


@pytest.fixture
def qa_on(monkeypatch):
    for flag in ("VISUAL_INTELLIGENCE_ENABLED", "VISUAL_NATIVE_RENDER_ENABLED", "VISUAL_RETRIEVAL_ENABLED", "EVE_QA_ENABLED"):
        monkeypatch.setattr(settings, flag, True)
    monkeypatch.setattr(orch.eve_cost_governor_service, "track_open", lambda t: True)
    record = MagicMock()
    monkeypatch.setattr(qa, "record_auto_result", record)
    return record


async def _run(plan, **patches):
    with (
        patch(f"{ORCH}.visual_planner_service.plan_visual", new=AsyncMock(return_value=plan)),
        patch(f"{ORCH}.visual_registry_service.find_reusable_vlo", return_value=None),
        patch(f"{ORCH}.visual_registry_service.upsert_visual_plan", return_value="plan-1") as upsert,
        patch(f"{ORCH}.get_config", return_value={"model": "m"}),
    ):
        result = await orch.plan_visual_for_step(journey_id="j1", step_id="s1", step_title="Water cycle",
                                                 content="c", learning_objective="o", age_group="all")
    return result, upsert


class TestChainWithQA:
    @pytest.mark.asyncio
    async def test_needs_review_stops_the_chain_and_queues_the_plan(self, qa_on):
        with (
            patch(f"{ORCH}.visual_recipe_service.generate_recipe", new=AsyncMock(return_value={"nodes": [1]})),
            patch(f"{ORCH}.eve_qa_service.review_candidate", new=AsyncMock(return_value=_result("needs_review"))),
            patch(f"{ORCH}.visual_registry_service.create_active_vlo", return_value="vlo-1") as create,
            patch(f"{ORCH}.visual_retrieval_service.retrieve_licensed_asset", new=AsyncMock()) as retrieve,
        ):
            result, upsert = await _run(_plan())
        assert result["strategy"] == "NATIVE_RENDER" and result["vlo_id"] == "vlo-1"
        assert upsert.call_args.kwargs["execution_status"] == "queued"
        assert create.call_args.kwargs["qa_verdict"] == "needs_review"
        retrieve.assert_not_called()
        qa_on.assert_called_once()

    @pytest.mark.asyncio
    async def test_retry_with_a_fresh_recipe_that_passes_is_used(self, qa_on):
        recipes = AsyncMock(side_effect=[{"v": 1}, {"v": 2}])
        reviews = AsyncMock(side_effect=[_result("needs_review"), _result("auto_approved")])
        with (
            patch(f"{ORCH}.visual_recipe_service.generate_recipe", new=recipes),
            patch(f"{ORCH}.eve_qa_service.review_candidate", new=reviews),
            patch(f"{ORCH}.visual_registry_service.create_active_vlo", return_value="vlo-2") as create,
        ):
            result, upsert = await _run(_plan())
        assert create.call_args.kwargs["recipe"] == {"v": 2}
        assert create.call_args.kwargs["qa_verdict"] == "auto_approved"
        assert upsert.call_args.kwargs["execution_status"] == "ready"

    @pytest.mark.asyncio
    async def test_rejected_native_falls_through_to_retrieval(self, qa_on):
        candidate = MagicMock(external_url="https://x/y.jpg", width=800, height=600)
        candidate.license = MagicMock(source="wikimedia_commons", license="CC BY", license_url="https://l",
                                      attribution="a", commercial_use_allowed=True, modification_allowed=True)
        reviews = AsyncMock(side_effect=[_result("rejected"), _result("rejected"), _result("auto_approved")])
        with (
            patch(f"{ORCH}.visual_recipe_service.generate_recipe", new=AsyncMock(return_value={"nodes": [1]})),
            patch(f"{ORCH}.eve_qa_service.review_candidate", new=reviews),
            patch(f"{ORCH}.visual_registry_service.create_active_vlo", return_value="vlo-bad"),
            patch(f"{ORCH}.visual_retrieval_service.retrieve_licensed_asset", new=AsyncMock(return_value=candidate)),
            patch(f"{ORCH}.visual_registry_service.create_active_vlo_with_asset", return_value="vlo-img") as with_asset,
        ):
            result, upsert = await _run(_plan())
        assert result["strategy"] == "RETRIEVE_LICENSED_ASSET" and result["vlo_id"] == "vlo-img"
        assert with_asset.call_args.kwargs["vlo"]["qa_verdict"] == "auto_approved"
        assert upsert.call_args.kwargs["execution_status"] == "ready"

    @pytest.mark.asyncio
    async def test_all_rejected_ends_text_only(self, qa_on, monkeypatch):
        monkeypatch.setattr(settings, "VISUAL_RETRIEVAL_ENABLED", False)
        with (
            patch(f"{ORCH}.visual_recipe_service.generate_recipe", new=AsyncMock(return_value={"nodes": [1]})),
            patch(f"{ORCH}.eve_qa_service.review_candidate", new=AsyncMock(return_value=_result("rejected"))),
            patch(f"{ORCH}.visual_registry_service.create_active_vlo", return_value="vlo-bad"),
        ):
            result, upsert = await _run(_plan())
        assert result["strategy"] == "TEXT_ONLY" and result["vlo_id"] is None

    @pytest.mark.asyncio
    async def test_qa_off_never_reviews(self, qa_on, monkeypatch):
        monkeypatch.setattr(settings, "EVE_QA_ENABLED", False)
        review = AsyncMock()
        with (
            patch(f"{ORCH}.visual_recipe_service.generate_recipe", new=AsyncMock(return_value={"nodes": [1]})),
            patch(f"{ORCH}.eve_qa_service.review_candidate", new=review),
            patch(f"{ORCH}.visual_registry_service.create_active_vlo", return_value="vlo-1") as create,
        ):
            result, upsert = await _run(_plan())
        review.assert_not_called()
        assert create.call_args.kwargs["qa_verdict"] is None
        assert upsert.call_args.kwargs["execution_status"] == "ready"


ROW = {"selected_strategy": "NATIVE_RENDER", "execution_status": "ready", "vlo_id": "vlo-1",
       "modality": "native_diagram", "renderer_type": "cycle", "recipe": {"nodes": []},
       "pedagogical_role": "explain", "vlo_status": "active", "qa_verdict": "needs_review",
       "asset_url": None, "asset_type": None, "asset_attribution": None, "asset_license_type": None,
       "asset_source_name": None}


@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient

    from app.core.auth import get_active_acting_uid, get_admin_user
    from app.main import app
    app.dependency_overrides[get_active_acting_uid] = lambda: ("u1", "u1")
    app.dependency_overrides[get_admin_user] = lambda: "admin-1"
    monkeypatch.setattr("app.api.v1.endpoints.journeys.assert_can_read_journey", lambda uid, jid: None)
    yield TestClient(app)
    app.dependency_overrides.clear()


class TestServingGate:
    def test_pending_review_is_withheld_when_qa_is_on(self, client, monkeypatch):
        monkeypatch.setattr(settings, "EVE_QA_ENABLED", True)
        with patch("app.api.v1.endpoints.journeys.get_step_visual_row", return_value=ROW) as get_row:
            body = client.get("/api/v1/journeys/j1/steps/s1/visual").json()
        assert body["status"] == "unavailable" and body.get("recipe") is None
        assert get_row.call_args.kwargs["with_qa"] is True

    def test_qa_off_serves_as_before(self, client, monkeypatch):
        monkeypatch.setattr(settings, "EVE_QA_ENABLED", False)
        with patch("app.api.v1.endpoints.journeys.get_step_visual_row", return_value={**ROW, "qa_verdict": None}):
            assert client.get("/api/v1/journeys/j1/steps/s1/visual").json()["status"] == "ready"

    def test_blocked_is_withheld_even_with_qa_off(self, client, monkeypatch):
        monkeypatch.setattr(settings, "EVE_QA_ENABLED", False)
        with patch("app.api.v1.endpoints.journeys.get_step_visual_row",
                   return_value={**ROW, "qa_verdict": None, "vlo_status": "blocked"}):
            assert client.get("/api/v1/journeys/j1/steps/s1/visual").json()["status"] == "unavailable"

    @pytest.mark.parametrize("verdict", [None, "auto_approved", "approved"])
    def test_servable_verdicts_are_shown(self, client, monkeypatch, verdict):
        monkeypatch.setattr(settings, "EVE_QA_ENABLED", True)
        with patch("app.api.v1.endpoints.journeys.get_step_visual_row", return_value={**ROW, "qa_verdict": verdict}):
            assert client.get("/api/v1/journeys/j1/steps/s1/visual").json()["status"] == "ready"


class TestReportEndpoint:
    URL = "/api/v1/journeys/j1/steps/s1/visual/report"

    def test_disabled_when_qa_is_off(self, client, monkeypatch):
        monkeypatch.setattr(settings, "EVE_QA_ENABLED", False)
        r = client.post(self.URL, json={"vloId": "vlo-1", "reason": "wrong"})
        assert r.status_code == 202 and r.json() == {"status": "disabled"}

    def test_only_the_steps_own_visual_can_be_reported(self, client, monkeypatch):
        monkeypatch.setattr(settings, "EVE_QA_ENABLED", True)
        report = MagicMock()
        monkeypatch.setattr(qa, "report_visual", report)
        with patch("app.api.v1.endpoints.journeys.get_step_visual_row", return_value=ROW):
            assert client.post(self.URL, json={"vloId": "other", "reason": "wrong"}).status_code == 404
            r = client.post(self.URL, json={"vloId": "vlo-1", "reason": "inappropriate", "note": "scary"})
        assert r.status_code == 202 and r.json() == {"status": "reported"}
        report.assert_called_once_with("vlo-1", "u1", "inappropriate", "scary")

    def test_unknown_reason_is_422(self, client, monkeypatch):
        monkeypatch.setattr(settings, "EVE_QA_ENABLED", True)
        assert client.post(self.URL, json={"vloId": "vlo-1", "reason": "meh"}).status_code == 422


class TestAdminQueue:
    def test_invalid_status(self, client):
        assert client.get("/api/v1/admin/eve/qa/queue?status=nope").status_code == 422

    def test_queue_and_stats(self, client, monkeypatch):
        monkeypatch.setattr(qa, "review_queue", lambda status, limit: [{"vlo_id": "v"}])
        monkeypatch.setattr(qa, "qa_stats", lambda days: {"days": days})
        assert client.get("/api/v1/admin/eve/qa/queue?status=sample").json() == {"status": "sample", "items": [{"vlo_id": "v"}]}
        assert client.get("/api/v1/admin/eve/qa/stats?days=7").json() == {"days": 7}

    def test_decision(self, client, monkeypatch):
        decide = MagicMock(return_value={"qa_verdict": "approved", "status": "active"})
        monkeypatch.setattr(qa, "apply_human_decision", decide)
        r = client.post("/api/v1/admin/eve/qa/vlo-1/decision", json={"decision": "approved", "reason": "fine"})
        assert r.status_code == 200 and r.json()["qa_verdict"] == "approved"
        decide.assert_called_once_with("vlo-1", "approved", "admin-1", "fine")
        assert client.post("/api/v1/admin/eve/qa/vlo-1/decision", json={"decision": "maybe"}).status_code == 422

    def test_decision_on_missing_vlo_is_404(self, client, monkeypatch):
        monkeypatch.setattr(qa, "apply_human_decision", lambda *a: None)
        assert client.post("/api/v1/admin/eve/qa/x/decision", json={"decision": "rejected"}).status_code == 404
