"""EVE Phase 5 (plans/eve-visual-engine): freshness layer and atoms, pure logic
and wiring with the database and models mocked."""
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from app.core.config import settings
from app.services import eve_atoms_service as atoms
from app.services import eve_freshness_service as fresh


# ── Normalising and matching ──────────────────────────────────────────────────

@pytest.mark.parametrize("raw,expected", [
    ("8,849 m", "8849 m"),
    ("1,391,000 km", "1391000 km"),
    ("  The  Sun. ", "the sun"),
    ("1,2,3", "1,2,3"),
    ("−5", "-5"),
])
def test_normalize(raw, expected):
    assert fresh.normalize(raw) == expected


def test_value_in_text_numbers_compare_as_numbers():
    assert fresh.value_in_text("8,849 metres", "Everest is 8849 m high")
    assert fresh.value_in_text("8849", '{"value": 8849.0}')
    assert not fresh.value_in_text("8,849", "Everest is 8,848 m high")
    assert fresh.value_in_text("5 to 70 km", "between 5 and 70 km thick")
    assert not fresh.value_in_text("5 to 70 km", "about 70 km thick")


def test_value_in_text_words_are_whole_words():
    assert fresh.value_in_text("Jupiter", "the largest planet is Jupiter.")
    assert not fresh.value_in_text("Mars", "Marshmallows are sweet")
    assert not fresh.value_in_text("x", "x marks the spot")  # too short to mean anything


def test_fact_matches_needs_value_and_a_term():
    fact = {"value": "8,849 m", "terms": ["Everest", "highest mountain"]}
    assert fresh.fact_matches(fact, "Mount Everest: 8849 m")
    assert not fresh.fact_matches(fact, "K2 is 8849 m")  # value without the subject
    assert not fresh.fact_matches(fact, "Everest is 8,848 m")  # subject without the value
    assert not fresh.fact_matches({"value": "8849", "terms": []}, "Everest 8849")


def test_content_hash_ignores_formatting_only():
    assert fresh.content_hash("Everest is 8,849 m") == fresh.content_hash("everest  is 8849 m.")
    assert fresh.content_hash("Everest is 8,849 m") != fresh.content_hash("Everest is 8,848 m")


# ── Sources ───────────────────────────────────────────────────────────────────

RSS = """<?xml version="1.0"?><rss><channel><title>Feed</title>
<item><title>Artemis III</title><description>&lt;p&gt;Launch moved to &lt;b&gt;2027&lt;/b&gt;&lt;/p&gt;</description></item>
<item><title>Second</title><description>Two</description></item>
</channel></rss>"""

ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>A</title><summary>B</summary></entry></feed>"""


def test_parse_rss_and_atom():
    assert fresh.parse_rss(RSS) == "Artemis III - Launch moved to 2027\nSecond - Two"
    assert fresh.parse_rss(ATOM) == "A - B"
    assert fresh.parse_rss("not xml") == ""


def test_parse_rss_refuses_entities():
    bomb = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>'
    assert fresh.parse_rss(bomb) == ""


@pytest.mark.asyncio
async def test_fetch_source_rss_must_be_https():
    with patch.object(fresh, "_get", new=AsyncMock(return_value=RSS)) as get:
        assert await fresh.fetch_source("rss", "http://example.com/feed") is None
        get.assert_not_called()
        assert "Artemis" in await fresh.fetch_source("rss", "https://example.com/feed")


@pytest.mark.asyncio
async def test_fetch_source_wikipedia_reads_the_extract():
    body = '{"query": {"pages": {"1": {"extract": "Everest is 8,849 m."}}}}'
    with patch.object(fresh, "_get", new=AsyncMock(return_value=body)) as get:
        assert await fresh.fetch_source("wikipedia", "Mount Everest") == "Everest is 8,849 m."
        assert get.call_args.kwargs["params"]["titles"] == "Mount Everest"
    with patch.object(fresh, "_get", new=AsyncMock(return_value="{}")):
        assert await fresh.fetch_source("wikipedia", "X") is None


# ── Extraction ────────────────────────────────────────────────────────────────

def test_fact_key_and_terms_validation():
    f = fresh.FactIn(key=" Everest_Height ", statement="Everest is tall", value="8,849 m", terms=[" Everest ", ""])
    assert f.key == "everest_height" and f.terms == ["Everest"]
    with pytest.raises(ValidationError):
        fresh.FactIn(key="has spaces", statement="abc", value="1")


def test_ground_facts_drops_invented_values_and_duplicates():
    src = "Mount Everest is 8,849 m high. It was first climbed in 1953."
    facts = [
        fresh.FactIn(key="height", statement="Height", value="8,849 m", terms=["Everest"]),
        fresh.FactIn(key="height", statement="Dup", value="8849", terms=["Everest"]),
        fresh.FactIn(key="first_ascent", statement="First ascent", value="1953", terms=["Everest"]),
        fresh.FactIn(key="deaths", statement="Invented", value="320", terms=["Everest"]),
    ]
    assert [f.key for f in fresh.ground_facts(facts, src)] == ["height", "first_ascent"]


@pytest.mark.asyncio
async def test_extract_facts_records_spend_and_grounds():
    model_out = ('{"facts": [{"key": "height", "statement": "Everest is 8,849 m", "value": "8,849 m", '
                 '"terms": ["Everest"]}, {"key": "Bad Key", "statement": "x y z", "value": "1"}, '
                 '{"key": "made_up", "statement": "Made up", "value": "9,999 m", "terms": ["Everest"]}]}')
    with patch("app.services.provider_service.complete_text", new=AsyncMock(return_value=(model_out, 1000, 200, 0))), \
         patch("app.services.eve_cost_governor_service.record_text_spend", new=AsyncMock()) as spend:
        facts, cents = await fresh.extract_facts("Everest", "Everest is 8,849 m high.", [])
    assert [f.key for f in facts] == ["height"]
    assert cents > 0
    assert spend.call_args.kwargs["tier"] == "freshness"


# ── refresh_source ────────────────────────────────────────────────────────────

SRC = {"id": "s1", "topic_key": "everest", "kind": "wikipedia", "ref": "Mount Everest", "title": "Everest"}


@pytest.mark.asyncio
async def test_unchanged_source_writes_nothing_and_calls_no_model():
    text = "Everest is 8,849 m."
    src = {**SRC, "content_hash": fresh.content_hash(text)}
    with patch.object(fresh, "fetch_source", new=AsyncMock(return_value=text)), \
         patch.object(fresh, "extract_facts", new=AsyncMock()) as extract, \
         patch.object(fresh, "get_db") as db:
        out = await fresh.refresh_source(src)
    assert out["status"] == "unchanged"
    extract.assert_not_called()
    db.assert_not_called()


@pytest.mark.asyncio
async def test_unreachable_source_writes_nothing():
    with patch.object(fresh, "fetch_source", new=AsyncMock(return_value=None)), \
         patch.object(fresh, "get_db") as db:
        assert (await fresh.refresh_source({**SRC, "content_hash": None}))["status"] == "unreachable"
    db.assert_not_called()


@pytest.mark.asyncio
async def test_closed_budget_keeps_the_old_hash_for_a_retry():
    with patch.object(fresh, "fetch_source", new=AsyncMock(return_value="new text")), \
         patch("app.services.eve_cost_governor_service.track_open", return_value=False), \
         patch.object(fresh, "mark_source") as mark, patch.object(fresh, "extract_facts", new=AsyncMock()) as ex:
        out = await fresh.refresh_source({**SRC, "content_hash": "old"})
    assert out["status"] == "budget_closed"
    mark.assert_not_called()
    ex.assert_not_called()


@pytest.mark.asyncio
async def test_changed_source_invalidates_only_changed_facts_and_replans():
    change = fresh.FactChange("height", "8,848 m", "8,849 m", "Everest is 8,849 m")
    applied = fresh.ApplyResult(changed=[change], added=["first_ascent"])
    with patch.object(fresh, "fetch_source", new=AsyncMock(return_value="Everest is 8,849 m. First climbed 1953.")), \
         patch("app.services.eve_cost_governor_service.track_open", return_value=True), \
         patch.object(fresh, "known_facts", return_value=[]), \
         patch.object(fresh, "extract_facts", new=AsyncMock(return_value=([], 0.02))), \
         patch.object(fresh, "apply_facts", return_value=applied), \
         patch.object(fresh, "invalidate_dependants", return_value=(2, [("j1", "s1"), ("j2", "s4")])) as inv, \
         patch.object(fresh, "mark_source") as mark, patch.object(fresh, "write_doc") as doc, \
         patch.object(fresh, "record_run") as run, \
         patch.object(fresh, "replan_steps", new=AsyncMock(return_value=2)) as replan:
        out = await fresh.refresh_source({**SRC, "content_hash": "old"})
    assert out["status"] == "changed" and out["vlos_invalidated"] == 2 and out["replanned"] == 2
    assert inv.call_args.args == ("everest", ["height"])  # only the changed fact, not the added one
    assert replan.call_args.args[0] == [("j1", "s1"), ("j2", "s4")]
    mark.assert_called_once()
    doc.assert_called_once_with("everest")
    assert run.call_args.kwargs["cost_cents"] == 0.02


@pytest.mark.asyncio
async def test_failed_extraction_keeps_the_old_hash():
    with patch.object(fresh, "fetch_source", new=AsyncMock(return_value="new")), \
         patch("app.services.eve_cost_governor_service.track_open", return_value=True), \
         patch.object(fresh, "known_facts", return_value=[]), \
         patch.object(fresh, "extract_facts", new=AsyncMock(side_effect=RuntimeError("model down"))), \
         patch.object(fresh, "mark_source") as mark:
        assert (await fresh.refresh_source({**SRC, "content_hash": "old"}))["status"] == "extraction_failed"
    mark.assert_not_called()


@pytest.mark.asyncio
async def test_refresh_is_off_without_the_flag(monkeypatch):
    monkeypatch.setattr(settings, "EVE_FRESHNESS_ENABLED", False)
    assert "skipped" in await fresh.refresh()


def test_link_vlo_is_a_noop_while_off(monkeypatch):
    monkeypatch.setattr(settings, "EVE_FRESHNESS_ENABLED", False)
    with patch.object(fresh, "get_db") as db:
        assert fresh.link_vlo("v1", ["Everest 8849 m"]) == 0
    db.assert_not_called()


def test_facts_note_lists_old_and_new():
    note = fresh.facts_note([fresh.FactChange("h", "8,848 m", "8,849 m", "Everest is 8,849 m tall")])
    assert "was 8,848 m, now 8,849 m" in note and "UP-TO-DATE FACTS" in note
    assert fresh.facts_note([]) == ""


@pytest.mark.asyncio
async def test_orchestrator_links_facts_only_when_on(monkeypatch):
    from app.services import visual_orchestrator_service as orch
    monkeypatch.setattr(settings, "EVE_FRESHNESS_ENABLED", True)
    with patch.object(orch.eve_freshness_service, "link_vlo") as link:
        await _plan_with_reuse(orch, monkeypatch)
    link.assert_called_once()
    assert link.call_args.args[0] == "vlo-1"
    monkeypatch.setattr(settings, "EVE_FRESHNESS_ENABLED", False)
    with patch.object(orch.eve_freshness_service, "link_vlo") as link:
        await _plan_with_reuse(orch, monkeypatch)
    link.assert_not_called()


async def _plan_with_reuse(orch, monkeypatch):
    from app.models.visual_schemas import VisualPlan
    plan = VisualPlan.model_validate({
        "visualRequired": True, "learningObjective": "o", "visualPattern": "comparison",
        "recommendedModality": "native_diagram", "pedagogicalRole": "explain",
        "concept": {"conceptKey": "everest", "canonicalName": "Everest"},
        "visualDescription": "Everest vs K2", "sourceFacts": ["Everest is 8,849 m"],
    })
    monkeypatch.setattr(settings, "VISUAL_INTELLIGENCE_ENABLED", True)
    with patch.object(orch.visual_planner_service, "plan_visual", new=AsyncMock(return_value=plan)), \
         patch.object(orch.visual_registry_service, "find_reusable_vlo", return_value={"id": "vlo-1"}), \
         patch.object(orch.visual_registry_service, "record_vlo_reuse"), \
         patch.object(orch.visual_registry_service, "upsert_visual_plan", return_value="p1"), \
         patch.object(orch.eve_cost_governor_service, "track_open", return_value=True), \
         patch.object(orch, "get_config", return_value={"model": "m"}):
        result = await orch.plan_visual_for_step("j1", "s1", "t", "c", "o")
    assert result["vlo_id"] == "vlo-1"


# ── Atoms ─────────────────────────────────────────────────────────────────────

GOOD_ATOMS = {
    "analogies": [{"text": "A mountain range is like a crumpled rug.", "maps_to": "folding of plates"}],
    "misconceptions": [{"belief": "Everest is the tallest from base", "correction": "Mauna Kea is taller base to peak"}],
    "questions": [
        {"question": f"Question number {i}?", "options": ["A", "B", "C", "D"], "answer_index": i % 4,
         "explanation": "Because it is."} for i in range(5)
    ],
}


def test_atom_set_validation():
    atoms.AtomSet.model_validate(GOOD_ATOMS)
    bad = {**GOOD_ATOMS, "questions": [{**GOOD_ATOMS["questions"][0], "answer_index": 4}] * 3}
    with pytest.raises(ValidationError):
        atoms.AtomSet.model_validate(bad)
    dup = {**GOOD_ATOMS, "questions": [{**GOOD_ATOMS["questions"][0], "options": ["A", "a", "B"]}] * 3}
    with pytest.raises(ValidationError):
        atoms.AtomSet.model_validate(dup)
    with pytest.raises(ValidationError):
        atoms.AtomSet.model_validate({**GOOD_ATOMS, "questions": GOOD_ATOMS["questions"][:2]})


def test_atom_key_format():
    assert atoms.atom_key("  Plate   Tectonics ", "teens", "en", 3) == "plate tectonics#teens#en#3"


def _ctx(pilot=True, enabled=True, epoch=2):
    return ({"topic_key": "geo", "title": "Geology", "enabled": enabled, "atoms_pilot": pilot}, epoch,
            [{"statement": "Everest is 8,849 m"}])


@pytest.mark.asyncio
async def test_atoms_refuse_when_off_or_not_pilot(monkeypatch):
    monkeypatch.setattr(settings, "EVE_ATOMS_ENABLED", False)
    with pytest.raises(atoms.AtomError, match="off"):
        await atoms.get_or_generate("geo", "plates")
    monkeypatch.setattr(settings, "EVE_ATOMS_ENABLED", True)
    with patch.object(atoms, "_context", return_value=_ctx(pilot=False)):
        with pytest.raises(atoms.AtomError, match="pilot"):
            await atoms.get_or_generate("geo", "plates")
    with patch.object(atoms, "_context", return_value=(None, 1, [])):
        with pytest.raises(atoms.AtomError, match="unknown"):
            await atoms.get_or_generate("geo", "plates")
    with pytest.raises(atoms.AtomError):
        await atoms.get_or_generate("geo", "plates", lang="English")


@pytest.mark.asyncio
async def test_atoms_cached_key_is_served_without_a_model_call(monkeypatch):
    monkeypatch.setattr(settings, "EVE_ATOMS_ENABLED", True)
    with patch.object(atoms, "_context", return_value=_ctx()), \
         patch.object(atoms, "get_cached", return_value={"atom_key": "plates#teens#en#2"}) as cached, \
         patch("app.services.provider_service.complete_text", new=AsyncMock()) as model:
        out = await atoms.get_or_generate("geo", "plates")
    assert out["cached"] is True
    assert cached.call_args.args[0] == "plates#teens#en#2"
    model.assert_not_called()


@pytest.mark.asyncio
async def test_atoms_generate_retry_with_error_then_safety_then_save(monkeypatch):
    import json
    from app.services.eve_qa_service import GateResult
    monkeypatch.setattr(settings, "EVE_ATOMS_ENABLED", True)
    outputs = [("{}", 100, 50, 0), (json.dumps(GOOD_ATOMS), 100, 400, 0)]
    with patch.object(atoms, "_context", return_value=_ctx()), \
         patch.object(atoms, "get_cached", return_value=None), \
         patch("app.services.eve_cost_governor_service.track_open", return_value=True), \
         patch("app.services.eve_cost_governor_service.record_text_spend", new=AsyncMock()), \
         patch("app.services.provider_service.complete_text", new=AsyncMock(side_effect=outputs)) as model, \
         patch("app.services.eve_qa_service.safety_gate",
               new=AsyncMock(return_value=GateResult("safety", True, hard=True))) as gate, \
         patch.object(atoms, "_save") as save:
        out = await atoms.get_or_generate("geo", "plates")
    assert model.call_count == 2
    assert "YOUR PREVIOUS ANSWER WAS REJECTED" in model.call_args_list[1].args[2]
    assert "Everest is 8,849 m" in model.call_args_list[0].args[2]  # current facts are the grounding
    assert gate.call_args.args[2] is True  # minor profile
    save.assert_called_once()
    assert out["atom_key"] == "plates#teens#en#2" and out["cost_cents"] > 0


@pytest.mark.asyncio
async def test_atoms_failing_safety_are_not_saved(monkeypatch):
    import json
    from app.services.eve_qa_service import GateResult
    monkeypatch.setattr(settings, "EVE_ATOMS_ENABLED", True)
    with patch.object(atoms, "_context", return_value=_ctx()), \
         patch.object(atoms, "get_cached", return_value=None), \
         patch("app.services.eve_cost_governor_service.track_open", return_value=True), \
         patch("app.services.eve_cost_governor_service.record_text_spend", new=AsyncMock()), \
         patch("app.services.provider_service.complete_text",
               new=AsyncMock(return_value=(json.dumps(GOOD_ATOMS), 1, 1, 0))), \
         patch("app.services.eve_qa_service.safety_gate",
               new=AsyncMock(return_value=GateResult("safety", False, hard=True, detail={"reason": "flagged"}))), \
         patch.object(atoms, "_save") as save:
        with pytest.raises(atoms.AtomError, match="safety"):
            await atoms.get_or_generate("geo", "plates")
    save.assert_not_called()


# ── Admin API ─────────────────────────────────────────────────────────────────

@pytest.fixture
def admin_client():
    from fastapi.testclient import TestClient

    from app.core.auth import get_admin_user
    from app.main import app
    app.dependency_overrides[get_admin_user] = lambda: "admin"
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


def test_admin_topic_key_and_source_validation(admin_client):
    r = admin_client.put("/api/v1/admin/eve/freshness/topics/Bad Key!", json={"title": "x y"})
    assert r.status_code == 422
    r = admin_client.post("/api/v1/admin/eve/freshness/topics/geo/sources", json={"kind": "rss", "ref": "http://x.y/f"})
    assert r.status_code == 422
    r = admin_client.post("/api/v1/admin/eve/freshness/topics/geo/sources", json={"kind": "web", "ref": "abc"})
    assert r.status_code == 422


def test_admin_refresh_409_when_off(admin_client, monkeypatch):
    monkeypatch.setattr(settings, "EVE_FRESHNESS_ENABLED", False)
    r = admin_client.post("/api/v1/admin/eve/freshness/refresh")
    assert r.status_code == 409 and r.json()["detail"]["error"] == "feature_off"


def test_admin_atoms_maps_errors_to_409(admin_client, monkeypatch):
    monkeypatch.setattr(settings, "EVE_ATOMS_ENABLED", False)
    r = admin_client.post("/api/v1/admin/eve/atoms", json={"topic_key": "geo", "concept_key": "plates"})
    assert r.status_code == 409 and r.json()["detail"]["error"] == "atoms_unavailable"


def test_scheduler_has_the_nightly_job():
    from app.services import scheduler
    with patch.object(scheduler.scheduler, "add_job") as add:
        scheduler.setup_scheduler()
    assert "eve_freshness_refresh" in [c.kwargs["id"] for c in add.call_args_list]


def test_values_must_be_atomic():
    with pytest.raises(ValidationError):
        fresh.FactIn(key="kk", statement="Jupiter is big", value="nearly 2.5 times that of all the other planets")
    assert fresh.FactIn(key="kk", statement="Jupiter is big", value=" 2.5   times ").value == "2.5 times"


def test_phrase_in_text_is_stricter_than_value_in_text():
    text = "The heart beats about 79 beats per minute; 72 people were surveyed."
    assert not fresh.phrase_in_text("72 beats per minute", text)
    assert fresh.phrase_in_text("79 beats per minute", text)
    assert fresh.phrase_in_text("8,848.86 m", "Everest is 8848.86 m high")


def _apply_with(rows, facts, text):
    from unittest.mock import MagicMock
    cur = MagicMock()
    cur.fetchall.return_value = rows
    conn = MagicMock()
    conn.__enter__.return_value.cursor.return_value.__enter__.return_value = cur
    with patch.object(fresh, "get_db", return_value=conn):
        return fresh.apply_facts("t", "src-1", facts, text), cur


def test_reworded_extraction_of_unchanged_text_is_not_a_change():
    rows = [{"fact_key": "hh", "value": "8,848.86 m", "source_id": "src-1"}]
    facts = [fresh.FactIn(key="hh", statement="s s", value="8,848.86 m (29,031 ft)", terms=["Everest"])]
    result, cur = _apply_with(rows, facts, "Everest is 8,848.86 m (29,031 ft) high")
    assert result.changed == [] and result.added == []


def test_gone_old_value_is_a_change_only_for_its_own_source():
    rows = [{"fact_key": "hh", "value": "8,848 m", "source_id": "src-1"}]
    facts = [fresh.FactIn(key="hh", statement="s s", value="8,849 m", terms=["Everest"])]
    result, _ = _apply_with(rows, facts, "Everest is 8,849 m high")
    assert [(c.old, c.new) for c in result.changed] == [("8,848 m", "8,849 m")]
    rows = [{"fact_key": "hh", "value": "8,848 m", "source_id": "other-source"}]
    result, _ = _apply_with(rows, facts, "Everest is 8,849 m high")
    assert result.changed == []


def test_fact_cache_loads_on_a_machine_booted_moments_ago(monkeypatch):
    """time.monotonic() counts from boot: a fresh CI runner must still load the facts."""
    from contextlib import contextmanager
    from unittest.mock import MagicMock

    from app.services import eve_freshness_service as fresh

    cur = MagicMock()
    cur.fetchall.return_value = [{"topic_key": "t", "fact_key": "k", "value": "1", "terms": ["x"]}]
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cur

    @contextmanager
    def fake_db():
        yield conn

    monkeypatch.setattr(fresh, "get_db", fake_db)
    monkeypatch.setattr(fresh.time, "monotonic", lambda: 10.0)
    fresh.clear_cache()
    try:
        assert [f["fact_key"] for f in fresh._all_facts()] == ["k"]
    finally:
        fresh.clear_cache()
