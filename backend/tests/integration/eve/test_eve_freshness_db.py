"""EVE Phase 5 acceptance (plans/eve-visual-engine) on real Postgres
(local ecalt_test, migration 030):
- an unchanged source writes nothing;
- a changed fact takes down only the visuals that depend on it;
- cost per topic per day is reported."""
from unittest.mock import AsyncMock, patch

import pytest

from app.core.config import settings
from app.core.database import get_db
from app.models.visual_schemas import visual_plan_text_only
from app.services import eve_atoms_service as atoms
from app.services import eve_cost_governor_service as gov
from app.services import eve_freshness_service as fresh
from app.services import visual_registry_service as reg

pytestmark = pytest.mark.schools_db

SOURCE_V1 = "Mount Everest is 8,848 m high. It was first climbed in 1953. K2 is 8,611 m."
SOURCE_V2 = "Mount Everest is 8,849 m high. It was first climbed in 1953. K2 is 8,611 m."


def _facts_for(text):
    height = "8,849 m" if "8,849" in text else "8,848 m"
    return [
        fresh.FactIn(key="everest_height", statement=f"Everest is {height} high", value=height,
                     terms=["Everest"]),
        fresh.FactIn(key="everest_first_ascent", statement="Everest was first climbed in 1953", value="1953",
                     terms=["Everest", "first climbed"]),
        fresh.FactIn(key="k2_height", statement="K2 is 8,611 m high", value="8,611 m", terms=["K2"]),
    ]


@pytest.fixture
def fdb(db, monkeypatch):
    monkeypatch.setattr(settings, "EVE_FRESHNESS_ENABLED", True)
    monkeypatch.setattr(settings, "EVE_ATOMS_ENABLED", True)
    gov.clear_caches()
    fresh.clear_cache()
    fresh.upsert_topic("mountains", "Mountains", atoms_pilot=True)
    src_id = fresh.add_source("mountains", "wikipedia", "Mount Everest")
    yield db, src_id
    fresh.clear_cache()


def _count(table):
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT count(*) AS n FROM {table}")
            return cur.fetchone()["n"]


def _snapshot():
    return {t: _count(t) for t in ("freshness_facts", "freshness_docs", "fact_deps", "eve_freshness_runs")}


def _vlo(concept, recipe):
    return reg.create_active_vlo(concept, "o", "all", "native_diagram", "explain", "comparison", recipe)


def _plan(vlo_id, journey, step):
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO journeys (id, question, title, description, estimated_hours, steps) "
                "VALUES (%s, 'q', 't', 'd', 1, %s::jsonb) ON CONFLICT DO NOTHING",
                (journey, '[{"id": "%s", "title": "Heights", "core_question": "How high?"}]' % step),
            )
            cur.execute("INSERT INTO step_content (journey_id, step_id, content) VALUES (%s, %s, %s) "
                        "ON CONFLICT DO NOTHING", (journey, step, "Everest is 8,848 m high."))
    reg.upsert_visual_plan(journey_id=journey, step_id=step, concept_key="c", plan=visual_plan_text_only("c", "o"),
                           planner_model="m", selected_strategy="NATIVE_RENDER", execution_status="ready",
                           vlo_id=vlo_id, planner_prompt_version=1)


async def _run(text):
    async def fake_extract(title, source_text, known):
        return fresh.ground_facts(_facts_for(source_text), source_text), 0.05

    with patch.object(fresh, "fetch_source", new=AsyncMock(return_value=text)), \
         patch.object(fresh, "extract_facts", new=fake_extract), \
         patch.object(fresh, "replan_steps", new=AsyncMock(return_value=0)) as replan:
        summary = await fresh.refresh("mountains")
    return summary, replan


@pytest.mark.asyncio
async def test_first_run_records_facts_doc_and_cost(fdb):
    summary, _ = await _run(SOURCE_V1)
    assert summary["changed"] == 1 and summary["cost_cents"] == 0.05
    facts = {f["fact_key"]: f for f in fresh.known_facts("mountains")}
    assert facts["everest_height"]["value"] == "8,848 m" and facts["everest_height"]["epoch"] == 1
    assert _count("freshness_docs") == 1
    report = fresh.report(30)
    assert report["by_topic"]["mountains"]["cost_cents"] == 0.05
    assert report["rows"][0]["facts_added"] == 3


@pytest.mark.asyncio
async def test_unchanged_source_writes_nothing(fdb):
    await _run(SOURCE_V1)
    before = _snapshot()
    summary, _ = await _run(SOURCE_V1)
    assert summary["unchanged"] == 1 and summary["cost_cents"] == 0
    assert _snapshot() == before
    # Formatting-only differences are not a change either.
    summary, _ = await _run(SOURCE_V1.replace("8,611", "8611") + "  ")
    assert summary["unchanged"] == 1 and _snapshot() == before


@pytest.mark.asyncio
async def test_changed_fact_invalidates_only_its_dependants(fdb):
    await _run(SOURCE_V1)
    shows_height = _vlo("everest-height", {"title": "Peaks", "items": [{"label": "Everest", "value": 8848}]})
    shows_k2 = _vlo("k2", {"title": "K2", "items": [{"label": "K2", "value": 8611}]})
    shows_ascent = _vlo("ascent", {"title": "Everest first climbed", "events": [{"when": "1953"}]})
    unrelated = _vlo("tea", {"title": "Tea", "items": [{"label": "Assam", "value": 8848}]})  # value, no term
    for v in (shows_height, shows_k2, shows_ascent, unrelated):
        fresh.link_vlo(v, [])
    _plan(shows_height, "jh", "s1")
    _plan(shows_k2, "jk", "s1")
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT vlo_id::text, fact_key FROM fact_deps ORDER BY fact_key")
            deps = {(r["vlo_id"], r["fact_key"]) for r in cur.fetchall()}
    assert deps == {(str(shows_height), "everest_height"), (str(shows_k2), "k2_height"),
                    (str(shows_ascent), "everest_first_ascent")}

    summary, replan = await _run(SOURCE_V2)
    assert summary["vlos_invalidated"] == 1
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id::text, status FROM visual_learning_objects")
            status = {r["id"]: r["status"] for r in cur.fetchall()}
            cur.execute("SELECT journey_id, vlo_id::text, execution_status FROM visual_plans ORDER BY journey_id")
            plans = {r["journey_id"]: (r["vlo_id"], r["execution_status"]) for r in cur.fetchall()}
    assert status[str(shows_height)] == "deprecated"
    assert {status[str(v)] for v in (shows_k2, shows_ascent, unrelated)} == {"active"}
    assert plans["jh"] == (None, "planned") and plans["jk"] == (str(shows_k2), "ready")
    assert replan.call_args.args[0] == [("jh", "s1")]
    changes = replan.call_args.args[1]
    assert [(c.key, c.old, c.new) for c in changes] == [("everest_height", "8,848 m", "8,849 m")]
    facts = {f["fact_key"]: f for f in fresh.known_facts("mountains")}
    assert facts["everest_height"]["epoch"] == 2 and facts["k2_height"]["epoch"] == 1
    # The deprecated VLO is never picked for reuse again.
    assert reg.find_reusable_vlo("everest-height", "o", "all", "native_diagram") is None


def test_step_context_reads_the_step(fdb):
    _plan(_vlo("x", {"title": "x"}), "jc", "s9")
    ctx = fresh._step_context("jc", "s9")
    assert ctx["step_title"] == "Heights" and ctx["learning_objective"] == "How high?"
    assert ctx["content"].startswith("Everest")
    assert fresh._step_context("jc", "missing") is None


@pytest.mark.asyncio
async def test_atoms_key_follows_the_topic_epoch_and_cost_is_reported(fdb):
    import json

    from app.services.eve_qa_service import GateResult
    from tests.unit.test_eve_freshness import GOOD_ATOMS

    await _run(SOURCE_V1)
    patches = dict(
        complete_text=patch("app.services.provider_service.complete_text",
                            new=AsyncMock(return_value=(json.dumps(GOOD_ATOMS), 1000, 2000, 0))),
        spend=patch("app.services.eve_cost_governor_service.record_text_spend", new=AsyncMock()),
        gate=patch("app.services.eve_qa_service.safety_gate",
                   new=AsyncMock(return_value=GateResult("safety", True, hard=True))),
    )
    with patches["complete_text"] as model, patches["spend"], patches["gate"]:
        first = await atoms.get_or_generate("mountains", "Plate tectonics")
        again = await atoms.get_or_generate("mountains", "Plate tectonics")
        assert first["atom_key"] == "plate tectonics#teens#en#1" and again["cached"] is True
        assert model.call_count == 1
        await _run(SOURCE_V2)  # one fact changed: epoch 2, a new key
        newer = await atoms.get_or_generate("mountains", "Plate tectonics")
        assert newer["atom_key"] == "plate tectonics#teens#en#2" and model.call_count == 2
    report = atoms.cost_report("mountains")
    assert report["topics"][0]["sets"] == 2 and report["topics"][0]["avg_cents"] > 0
    assert fresh.report(30)["rows"][0]["atoms_generated"] == 2
