"""EVE Phase 1 wiring (plans/eve-visual-engine): the governor around T2
image generation, atomic VLO+asset writes with provenance, the planning
pre-check, and the admin endpoints."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.config import settings
from app.services import eve_cost_governor_service as gov
from app.services import visual_image_service as vis
from app.services import visual_registry_service as reg

IMG_CFG = {"provider": "openai", "model": "gpt-image-1-mini"}


@pytest.fixture(autouse=True)
def _clean():
    gov.reset_breakers()
    yield
    gov.reset_breakers()


@pytest.fixture
def storage_on(monkeypatch):
    monkeypatch.setattr(vis, "images_enabled", lambda: True)
    monkeypatch.setattr(vis, "get_config", lambda _t: IMG_CFG)


class TestGovernedImageGeneration:
    @pytest.mark.asyncio
    async def test_denied_reservation_never_calls_the_provider(self, storage_on, monkeypatch):
        monkeypatch.setattr(gov, "reserve", lambda *a, **k: (None, []))
        gen = AsyncMock()
        monkeypatch.setattr(vis, "generate_visual_image", gen)
        assert await vis.generate_step_visual("a leaf", uid=None) is None
        gen.assert_not_called()

    @pytest.mark.asyncio
    async def test_provider_failure_releases_and_feeds_the_breaker(self, storage_on, monkeypatch):
        res = gov.Reservation("A", "T2", 0.5, None)
        monkeypatch.setattr(gov, "reserve", lambda *a, **k: (res, []))
        release, results = MagicMock(), []
        monkeypatch.setattr(gov, "release", release)
        monkeypatch.setattr(gov, "record_provider_result", lambda p, ok: results.append((p, ok)))
        monkeypatch.setattr(vis, "generate_visual_image", AsyncMock(side_effect=RuntimeError("boom")))
        assert await vis.generate_step_visual("a leaf", uid=None) is None
        release.assert_called_once_with(res)
        assert results == [("openai", False)]

    @pytest.mark.asyncio
    async def test_success_settles_at_the_low_quality_price_and_reports_provenance(self, storage_on, monkeypatch):
        res = gov.Reservation("A", "T2", 0.5, None)
        reserve_args = []
        monkeypatch.setattr(gov, "reserve", lambda *a, **k: (reserve_args.append(a), (res, []))[1])
        settle = MagicMock()
        monkeypatch.setattr(gov, "settle", settle)
        monkeypatch.setattr(vis, "generate_visual_image", AsyncMock(return_value=(b"img", "gpt-image-1-mini", "image/webp")))
        monkeypatch.setattr(vis, "upload_visual_image", AsyncMock(return_value="https://x/y.webp"))
        result = await vis.generate_step_visual("a leaf", uid=None)
        assert reserve_args == [("A", "T2", 0.5, "openai")]
        settle.assert_called_once_with(res, 0.5)
        assert result["cost_cents"] == 0.5
        assert result["prompt_hash"] == vis.prompt_hash("a leaf")

    @pytest.mark.asyncio
    async def test_learner_budget_is_still_checked_first(self, storage_on, monkeypatch):
        reserve = MagicMock()
        monkeypatch.setattr(gov, "reserve", reserve)
        with patch("app.services.subscription_service.check_budget", return_value=(False, "exhausted")):
            assert await vis.generate_step_visual("a leaf", uid="u1") is None
        reserve.assert_not_called()

    @pytest.mark.asyncio
    async def test_upload_sends_apikey_header(self, monkeypatch):
        monkeypatch.setattr(settings, "SUPABASE_URL", "https://proj.supabase.co")
        monkeypatch.setattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "sb_secret_abc")
        post = AsyncMock(return_value=MagicMock(raise_for_status=lambda: None))
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=MagicMock(post=post))
        client.__aexit__ = AsyncMock(return_value=False)
        with patch("app.services.visual_image_service.httpx.AsyncClient", return_value=client):
            await vis.upload_visual_image("abc", b"x")
        assert post.call_args.kwargs["headers"]["apikey"] == "sb_secret_abc"


def _cursor_conn():
    cur = MagicMock()
    cur.fetchone.side_effect = [{"id": "vlo-1"}, {"id": "asset-1"}]
    conn = MagicMock()
    conn.__enter__.return_value.cursor.return_value.__enter__.return_value = cur
    return cur, conn


class TestAtomicVloAndAsset:
    def test_vlo_and_asset_share_one_transaction(self, monkeypatch):
        cur, conn = _cursor_conn()
        get_db = MagicMock(return_value=conn)
        monkeypatch.setattr(reg, "get_db", get_db)
        vlo_id = reg.create_active_vlo_with_asset(
            vlo=dict(concept_key="leaf", learning_objective="o", grade_band="all", modality="generated_image",
                     pedagogical_role="explain"),
            asset=dict(asset_type="webp", external_url="u", prompt_hash="ph", model_version="m",
                       cost_cents=0.5, ai_generated=True),
        )
        assert vlo_id == "vlo-1"
        assert get_db.call_count == 1 and cur.execute.call_count == 2
        sql, params = cur.execute.call_args_list[1].args
        assert sql.startswith("INSERT INTO visual_assets (vlo_id, asset_type, external_url, status, prompt_hash,")
        assert params[0] == "vlo-1" and "ph" in params and True in params

    def test_unknown_asset_column_is_refused_before_sql(self, monkeypatch):
        cur = MagicMock()
        with pytest.raises(ValueError):
            reg._insert_asset(cur, "vlo-1", asset_type="webp", **{"x; DROP TABLE": 1})
        cur.execute.assert_not_called()


class TestPlanningPreCheck:
    @pytest.mark.asyncio
    async def test_closed_track_skips_planning(self, monkeypatch):
        from app.services import visual_orchestrator_service as orch
        monkeypatch.setattr(settings, "VISUAL_INTELLIGENCE_ENABLED", True)
        monkeypatch.setattr(gov, "track_open", lambda track: False)
        with patch("app.services.visual_orchestrator_service.visual_planner_service.plan_visual", new=AsyncMock()) as plan:
            result = await orch.plan_visual_for_step(
                journey_id="j1", step_id="s1", step_title="t", content="c", learning_objective="o",
            )
        assert result["status"] == "skipped"
        plan.assert_not_called()


class TestAdminEndpoints:
    @pytest.fixture
    def client(self):
        from fastapi.testclient import TestClient

        from app.core.auth import get_admin_user
        from app.main import app
        app.dependency_overrides[get_admin_user] = lambda: "admin-1"
        yield TestClient(app)
        app.dependency_overrides.pop(get_admin_user, None)

    def test_requires_admin(self):
        from fastapi.testclient import TestClient

        from app.main import app
        assert TestClient(app).get("/api/v1/admin/eve/budget").status_code in (401, 403)

    def test_unknown_budget_key_is_404(self, client):
        assert client.put("/api/v1/admin/eve/config/nope", json={"value": 1}).status_code == 404

    def test_percentage_over_100_is_rejected(self, client):
        assert client.put("/api/v1/admin/eve/config/pool_share_pct", json={"value": 150}).status_code == 422

    def test_config_update_is_written(self, client, monkeypatch):
        set_cfg = MagicMock()
        monkeypatch.setattr(gov, "set_budget_config", set_cfg)
        r = client.put("/api/v1/admin/eve/config/pool_floor_cents", json={"value": 8000})
        assert r.status_code == 200
        set_cfg.assert_called_once_with("pool_floor_cents", 8000.0)

    def test_kill_switch_scope_is_validated(self, client, monkeypatch):
        set_switch = MagicMock()
        monkeypatch.setattr(gov, "set_kill_switch", set_switch)
        assert client.put("/api/v1/admin/eve/kill-switches/whatever", json={"tripped": True}).status_code == 422
        assert client.put("/api/v1/admin/eve/kill-switches/tier:", json={"tripped": True}).status_code == 422
        r = client.put("/api/v1/admin/eve/kill-switches/tier:T2", json={"tripped": True, "reason": "test"})
        assert r.status_code == 200
        set_switch.assert_called_once_with("tier:T2", True, "test", "admin-1")

    def test_missing_asset_is_404(self, client, monkeypatch):
        monkeypatch.setattr(reg, "get_asset_provenance", lambda _id: None)
        assert client.get("/api/v1/admin/eve/provenance/abc").status_code == 404
