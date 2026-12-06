"""EVE Phase 3 acceptance (plans/eve-visual-engine): routing persistence on
real Postgres with pgvector (local ecalt_test, migration 029)."""
import concurrent.futures
import math

import pytest

from app.core.config import settings
from app.services import eve_cost_governor_service as gov
from app.services import eve_routing_service as routing
from app.services import visual_registry_service as reg

pytestmark = pytest.mark.schools_db


@pytest.fixture
def rdb(db, monkeypatch):
    for flag in ("EVE_ROUTING_ENABLED", "EVE_OWN_ASSET_SEARCH_ENABLED", "EVE_QA_ENABLED"):
        monkeypatch.setattr(settings, flag, True)
    gov.clear_caches()
    routing._vector_schema_cache.clear()
    yield db
    gov.clear_caches()


def _image_vlo(concept, band="all", verdict=None, brief_id=None, modality="retrieved_image"):
    return reg.create_active_vlo_with_asset(
        vlo=dict(concept_key=concept, learning_objective="o", grade_band=band, modality=modality,
                 pedagogical_role="explain", qa_verdict=verdict, brief_id=brief_id),
        asset=dict(asset_type="external_embed", external_url=f"https://x/{concept}.jpg"),
    )


def _unit(i, n=512):
    v = [0.0] * n
    v[i] = 1.0
    return v


def _mix(a, b, weight):
    v = [x * weight + y * (1 - weight) for x, y in zip(a, b)]
    norm = math.sqrt(sum(x * x for x in v))
    return [x / norm for x in v]


def test_claims_are_exclusive_and_expire(rdb):
    assert routing.claim_brief("b1") is True
    assert routing.claim_brief("b1") is False
    with rdb.cursor() as cur:
        cur.execute("UPDATE eve_brief_claims SET claimed_until = now() - interval '1 second' WHERE brief_id = 'b1'")
    assert routing.claim_brief("b1") is True  # stale claim taken over
    routing.release_brief("b1")
    assert routing.claim_brief("b1") is True


def test_concurrent_claims_grant_exactly_one(rdb):
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda _: routing.claim_brief("herd"), range(12)))
    assert results.count(True) == 1


def test_find_by_brief_only_returns_servable(rdb):
    _image_vlo("held", verdict="needs_review", brief_id="bb")
    assert routing.find_vlo_by_brief("bb") is None
    ok = _image_vlo("fine", verdict="auto_approved", brief_id="bb")
    assert str(routing.find_vlo_by_brief("bb")["id"]) == str(ok)


def test_learner_quota_counts_per_day(rdb, monkeypatch):
    monkeypatch.setattr(routing, "learner_t2_limit", lambda uid: 2)
    assert [routing.consume_learner_t2("u1") for _ in range(3)] == [True, True, False]
    assert routing.consume_learner_t2("u2") is True
    monkeypatch.setattr(routing, "learner_t2_limit", lambda uid: 0)
    assert routing.consume_learner_t2("u3") is False


def test_own_asset_candidates_threshold_band_and_qa(rdb):
    near = _image_vlo("aurora", band="all", verdict="auto_approved")
    routing.store_embedding(near, _unit(0))
    second = _image_vlo("aurora-2", band="all")
    routing.store_embedding(second, _mix(_unit(0), _unit(6), 0.8))
    adults_only = _image_vlo("aurora-adult", band="adults")
    routing.store_embedding(adults_only, _unit(1))
    blocked = _image_vlo("aurora-bad", band="all", verdict="rejected")
    routing.store_embedding(blocked, _unit(2))
    native = reg.create_active_vlo(concept_key="cycle", learning_objective="o", grade_band="all",
                                   modality="native_diagram", pedagogical_role="explain", renderer_type="cycle",
                                   recipe={"a": 1})
    routing.store_embedding(native, _unit(3))

    query = _mix(_unit(0), _unit(5), 0.95)
    hits = routing.find_similar_vlos(query, "kids", 0.6)
    assert [str(h["id"]) for h in hits] == [str(near), str(second)]   # nearest first
    assert hits[0]["asset_url"] == "https://x/aurora.jpg" and hits[0]["similarity"] > 0.95
    assert routing.find_similar_vlos(query, "kids", 0.6, limit=1)[0]["id"] == hits[0]["id"]
    # Too far: below the threshold.
    assert routing.find_similar_vlos(_unit(7), "kids", 0.6) == []
    # An adults-only image never reaches a young audience; adults may use it.
    assert routing.find_similar_vlos(_unit(1), "kids", 0.6) == []
    assert str(routing.find_similar_vlos(_unit(1), "adults", 0.6)[0]["id"]) == str(adults_only)
    # Rejected images and diagrams are never matched.
    assert routing.find_similar_vlos(_unit(2), "adults", 0.99) == []
    assert routing.find_similar_vlos(_unit(3), "adults", 0.99) == []


def test_brief_id_is_kept_on_conflict(rdb):
    first = _image_vlo("same")
    again = reg.create_active_vlo(concept_key="same", learning_objective="o", grade_band="all",
                                  modality="retrieved_image", pedagogical_role="explain", renderer_type=None,
                                  recipe={}, brief_id="later")
    assert str(first) == str(again)
    with rdb.cursor() as cur:
        cur.execute("SELECT brief_id FROM visual_learning_objects WHERE id = %s", (first,))
        assert cur.fetchone()[0] == "later"


def test_routing_stats_reports_t0_t1_share(rdb):
    from app.models.visual_schemas import visual_plan_text_only
    with rdb.cursor() as cur:
        cur.execute("INSERT INTO journeys (id, question, title, description, estimated_hours) "
                    "VALUES ('jr', 'q', 't', 'd', 1) ON CONFLICT DO NOTHING")
    rows = [("NATIVE_RENDER", "ready"), ("OWN_ASSET", "ready"), ("RETRIEVE_LICENSED_ASSET", "ready"),
            ("GENERATE_IMAGE", "ready"), ("TEXT_ONLY", "skipped"), ("NONE", "skipped")]
    for i, (strategy, status) in enumerate(rows):
        reg.upsert_visual_plan(journey_id="jr", step_id=f"s{i}", concept_key="c", plan=visual_plan_text_only("c", "o"),
                               planner_model="m", selected_strategy=strategy, execution_status=status,
                               vlo_id=None, planner_prompt_version=5)
    stats = routing.routing_stats(30)
    assert stats["plans"] == 6 and stats["served"] == 4
    assert stats["served_by_tier"] == {"T0": 2, "T1": 1, "T2": 1}
    assert stats["t0_t1_share_pct"] == 75.0

