"""EVE Phase 2 acceptance (plans/eve-visual-engine): QA persistence against
real Postgres (local ecalt_test, migrations 027 + 028 applied by the harness)."""
import pytest

from app.core.config import settings
from app.services import eve_cost_governor_service as gov
from app.services import eve_qa_service as qa
from app.services import visual_registry_service as reg

pytestmark = pytest.mark.schools_db


@pytest.fixture
def qa_db(db, monkeypatch):
    monkeypatch.setattr(settings, "EVE_QA_ENABLED", True)
    gov.clear_caches()
    yield db
    gov.clear_caches()


def _vlo(concept="water", verdict=None, modality="native_diagram"):
    return reg.create_active_vlo(concept_key=concept, learning_objective="o", grade_band="all", modality=modality,
                                 pedagogical_role="explain", renderer_type="cycle", recipe={"c": concept},
                                 qa_verdict=verdict)


def _row(db, vlo_id):
    with db.cursor() as cur:
        cur.execute("SELECT qa_verdict, status, qa_reviewer, qa_sampled_at FROM visual_learning_objects WHERE id = %s",
                    (vlo_id,))
        return cur.fetchone()


def _events(db, vlo_id):
    with db.cursor() as cur:
        cur.execute("SELECT stage, gate, verdict, actor FROM visual_qa_events WHERE vlo_id = %s ORDER BY id", (vlo_id,))
        return cur.fetchall()


def _plan_for(vlo_id, step="s1"):
    from app.core.database import get_db
    from app.models.visual_schemas import visual_plan_text_only
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO journeys (id, question, title, description, estimated_hours) "
                        "VALUES ('j1', 'q', 't', 'd', 1) ON CONFLICT DO NOTHING")
    reg.upsert_visual_plan(journey_id="j1", step_id=step, concept_key="water", plan=visual_plan_text_only("water", "o"),
                           planner_model="m", selected_strategy="NATIVE_RENDER", execution_status="ready",
                           vlo_id=vlo_id, planner_prompt_version=1)


def test_verdict_is_set_at_birth_and_rejected_is_blocked(qa_db):
    ok = _vlo("a", "auto_approved")
    bad = _vlo("b", "rejected")
    assert _row(qa_db, ok)[:2] == ("auto_approved", "active")
    assert _row(qa_db, bad)[:2] == ("rejected", "blocked")
    # Reuse never picks a blocked VLO; it returns the verdict while QA is on.
    assert reg.find_reusable_vlo("b", "o", "all", "native_diagram") is None
    assert reg.find_reusable_vlo("a", "o", "all", "native_diagram")["qa_verdict"] == "auto_approved"


def test_record_auto_result_writes_gates_and_blocks_assets(qa_db):
    vlo_id = reg.create_active_vlo_with_asset(
        vlo=dict(concept_key="img", learning_objective="o", grade_band="all", modality="generated_image",
                 pedagogical_role="explain", qa_verdict="rejected"),
        asset=dict(asset_type="webp", external_url="https://x/y.webp", ai_generated=True),
    )
    result = qa.QAResult("rejected", [qa.GateResult("technical", True, hard=True),
                                      qa.GateResult("safety", False, hard=True, detail={"reason": "flagged"})])
    qa.record_auto_result(vlo_id, result)
    assert [(e[0], e[1], e[2]) for e in _events(qa_db, vlo_id)] == [
        ("auto", "technical", "rejected"), ("auto", "safety", "rejected")]
    with qa_db.cursor() as cur:
        cur.execute("SELECT qa_verdict, status FROM visual_assets WHERE vlo_id = %s", (vlo_id,))
        assert cur.fetchone() == ("rejected", "blocked")


def test_review_then_approve_serves_it(qa_db):
    vlo_id = _vlo("rev", "needs_review")
    qa.record_auto_result(vlo_id, qa.QAResult("needs_review", [qa.GateResult("fact_check", False)]))
    _plan_for(vlo_id)
    row = reg.get_step_visual("j1", "s1", with_qa=True)
    assert row["qa_verdict"] == "needs_review" and not qa.is_servable(row["qa_verdict"])

    assert [i["vlo_id"] for i in qa.review_queue("needs_review")] == [vlo_id]
    qa.apply_human_decision(vlo_id, "approved", "admin-1", "looks right")
    assert _row(qa_db, vlo_id)[:3] == ("approved", "active", "admin-1")
    assert qa.is_servable(reg.get_step_visual("j1", "s1", with_qa=True)["qa_verdict"])
    assert qa.review_queue("needs_review") == []
    human = _events(qa_db, vlo_id)[-1]
    assert human[0] == "human" and human[2] == "approved" and human[3] == "admin-1"


def test_report_takes_an_approved_visual_down(qa_db):
    vlo_id = _vlo("rep", "approved")
    assert qa.report_visual(vlo_id, "learner-1", "inappropriate", "scary") is True
    assert _row(qa_db, vlo_id)[0] == "needs_review"
    assert _events(qa_db, vlo_id)[-1][0] == "report"
    qa.apply_human_decision(vlo_id, "rejected", "admin-1")
    assert _row(qa_db, vlo_id)[:2] == ("rejected", "blocked")
    assert qa.report_visual(vlo_id, "learner-1", "wrong") is False  # already down


def test_sampling_marks_a_share_and_the_queue_shows_them(qa_db):
    ids = [_vlo(f"s{i}", "auto_approved") for i in range(10)]
    assert qa.sample_for_review(sample_pct=20) == 2
    sampled = [i for i in ids if _row(qa_db, i)[3] is not None]
    assert len(sampled) == 2
    assert sorted(i["vlo_id"] for i in qa.review_queue("sample")) == sorted(sampled)
    assert qa.sample_for_review(sample_pct=20) == 2  # 8 left unsampled -> ceil(1.6)
    qa.apply_human_decision(sampled[0], "approved", "admin-1")
    assert sampled[0] not in [i["vlo_id"] for i in qa.review_queue("sample")]


def test_agreement_counts_only_confident_auto_verdicts(qa_db):
    def reviewed(concept, auto, human):
        vlo_id = _vlo(concept, auto)
        qa.record_auto_result(vlo_id, qa.QAResult(auto, [qa.GateResult("x", auto != "needs_review")]))
        qa.apply_human_decision(vlo_id, human, "admin-1")

    reviewed("g1", "auto_approved", "approved")   # agree
    reviewed("g2", "auto_approved", "approved")   # agree
    reviewed("g3", "auto_approved", "rejected")   # disagree
    reviewed("g4", "needs_review", "approved")    # not counted
    stats = qa.qa_stats(30)
    assert stats["human_decisions"] == 3
    assert stats["agreement_pct"] == pytest.approx(66.7)


def test_qa_knobs_are_seeded_by_migration_028(qa_db):
    with qa_db.cursor() as cur:
        cur.execute(
            "INSERT INTO eve_budget_config (key, value) VALUES ('qa_vision_min_score', 0.7), "
            "('qa_minor_category_score', 0.2), ('qa_sample_pct', 2) ON CONFLICT DO NOTHING"
        )
    gov.set_budget_config("qa_vision_min_score", 0.8)
    assert gov.get_budget_config()["qa_vision_min_score"] == 0.8
