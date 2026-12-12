"""EVE Phase 4 templates (plans/eve-visual-engine): the safe maths checker,
every new recipe schema (valid cases and the maths/data errors it must
catch), the flag that holds them back until the renderers ship, alt text and
motion for every visual."""
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from app.core.config import settings
from app.models.visual_recipe_schemas import PATTERN_SCHEMAS, validate_recipe
from app.models.visual_schemas import (BASE_PATTERNS, TEMPLATE_V2_PATTERNS, ConceptProperties, VisualConcept,
                                       VisualPlan)
from app.services import visual_math as vm
from app.services import visual_presentation_service as present
from app.services.visual_router_service import RouterFlags, capability_fit, select_strategy


# ── Maths checker ────────────────────────────────────────────────────────────

class TestParser:
    @pytest.mark.parametrize("text,env,value", [
        ("2x + 3", {"x": 2}, 7),
        ("3(x+1)", {"x": 1}, 6),
        ("(x+1)(x-1)", {"x": 3}, 8),
        ("2^3^2", {}, 512),           # right-associative
        ("-x^2", {"x": 3}, -9),
        ("sqrt(16) + abs(-2)", {}, 6),
        ("2 pi", {}, 6.283185307179586),
        ("sin x", {"x": 0}, 0),
        ("xy", {"x": 2, "y": 5}, 10),
        ("3 × 4 − 2", {}, 10),
        ("x²", {"x": 3}, 9),
    ])
    def test_evaluates(self, text, env, value):
        assert vm.evaluate(vm.parse_expression(text), env) == pytest.approx(value)

    @pytest.mark.parametrize("text", [
        "__import__('os')", "x; y", "x[0]", "'a'", "x.real", "1 +", "(x", "a" * 200, "x = = 2", "{x}",
    ])
    def test_refuses_anything_outside_the_grammar(self, text):
        with pytest.raises(vm.MathError):
            if "=" in text:
                vm.parse_relation(text)
            else:
                vm.parse_expression(text)

    def test_letters_are_only_ever_variables_or_known_functions(self):
        # Nothing is looked up or executed: "exec" is e*x*e*c.
        assert vm.variables(vm.parse_expression("exec(1)")) == {"x", "c"}


class TestEquivalence:
    @pytest.mark.parametrize("steps,first_bad", [
        (["2x + 3 = 7", "2x = 4", "x = 2"], None),
        (["2x + 3 = 7", "2x = 4", "x = 3"], 2),
        (["(x+1)^2", "x^2 + 2x + 1"], None),
        (["(x+1)^2", "x^2 + 1"], 1),
        (["v = d/t", "d = v t", "t = d/v"], None),       # rearranging a formula
        (["v = d/t", "d = v/t"], 1),
        (["x^2 - 5x + 6 = 0", "(x-2)(x-3) = 0"], None),
        (["x^2 = 9", "x = 3"], 1),                        # dropped the negative root
        (["sin(x)^2 + cos(x)^2", "1"], None),
        (["1/x = 2", "x = 1/2"], None),
        (["2x + 3 = 7", "2x = 4 +"], 1),                  # unparseable step
    ])
    def test_steps(self, steps, first_bad):
        assert vm.steps_equivalent(steps) == first_bad

    def test_poles_are_not_roots(self):
        assert vm.equations_equivalent("1/x = 0", "0 = 1")

    def test_chained_inequality(self):
        rel = vm.parse_relation("-1 < x <= 3")
        assert [vm.relation_holds(rel, v, "x") for v in (-1, 0, 3, 3.5)] == [False, True, True, False]


# ── Schemas ──────────────────────────────────────────────────────────────────

VALID = {
    "equation_reveal": {"title": "Solve", "steps": [
        {"expression": "2x + 3 = 7", "explanation": "start"}, {"expression": "2x = 4", "explanation": "subtract 3"},
        {"expression": "x = 2", "explanation": "divide by 2"}]},
    "plot": {"title": "Squares", "xLabel": "x", "yLabel": "y", "xRange": [-3, 3], "yRange": [0, 9],
             "series": [{"id": "f", "label": "y = x^2", "kind": "function", "expression": "x^2"},
                        {"id": "d", "label": "data", "kind": "points", "points": [[0, 0], [1, 1.2]]}],
             "annotations": [{"x": 2, "y": 4, "label": "(2, 4)", "onSeries": "f"},
                             {"x": 1, "y": 1.2, "label": "measured", "onSeries": "d"}]},
    "number_line": {"title": "x > -1", "min": -5, "max": 5, "tick": 1, "inequality": "x > -1",
                    "intervals": [{"start": -1, "end": 5, "includeStart": False, "includeEnd": True}],
                    "marks": [{"value": -1, "style": "open"}]},
    "scale_compare": {"title": "Sizes", "unit": "m", "logScale": True,
                      "items": [{"id": "c", "label": "cell", "value": 1e-5}, {"id": "e", "label": "Earth", "value": 1.27e7}]},
    "trajectory": {"title": "Kick", "initialSpeed": 20, "launchAngleDeg": 45, "claimedRange": 40.77,
                   "claimedMaxHeight": 10.19, "claimedFlightTime": 2.883},
    "cutaway": {"title": "Earth", "subject": "Earth", "thicknessUnit": "km", "layers": [
        {"id": "crust", "label": "Crust", "thickness": 35}, {"id": "mantle", "label": "Mantle", "thickness": 2900},
        {"id": "outer", "label": "Outer core", "thickness": 2200}, {"id": "inner", "label": "Inner core", "thickness": 1220}]},
    "map_overlay": {"title": "Capitals", "bounds": [60, 5, 100, 40], "highlightCountries": ["IN"],
                    "markers": [{"id": "d", "label": "New Delhi", "lat": 28.61, "lon": 77.21}]},
}


class TestSchemas:
    def test_every_pattern_has_a_schema(self):
        assert set(PATTERN_SCHEMAS) == set(BASE_PATTERNS) | set(TEMPLATE_V2_PATTERNS)

    @pytest.mark.parametrize("pattern", TEMPLATE_V2_PATTERNS)
    def test_valid_example(self, pattern):
        assert validate_recipe(pattern, VALID[pattern]).pattern == pattern

    @pytest.mark.parametrize("pattern,change,message", [
        ("equation_reveal", {"steps": [{"expression": "2x + 3 = 7", "explanation": "a"},
                                       {"expression": "x = 5", "explanation": "b"}]}, "does not follow"),
        ("equation_reveal", {"steps": [{"expression": "2x + 3 = 7", "explanation": "a"},
                                       {"expression": "2x", "explanation": "b"}]}, "all equations"),
        ("plot", {"annotations": [{"x": 2, "y": 5, "label": "wrong", "onSeries": "f"}]}, "is not on"),
        ("plot", {"annotations": [{"x": 2, "y": 4, "label": "?", "onSeries": "nope"}]}, "unknown series"),
        ("plot", {"xRange": [3, -3]}, "min < max"),
        ("plot", {"series": [{"id": "f", "label": "f", "kind": "function", "expression": "sqrt(x - 100)"}],
                  "annotations": []}, "undefined"),
        ("plot", {"series": [{"id": "f", "label": "f", "kind": "function", "expression": "x y"}],
                  "annotations": []}, "only use x"),
        ("plot", {"series": [{"id": "d", "label": "d", "kind": "points", "points": [[0, 0], [9, 1]]}],
                  "annotations": []}, "outside xRange"),
        ("number_line", {"intervals": [{"start": -1, "end": 5, "includeStart": True}]}, "disagrees"),   # > drawn as >=
        ("number_line", {"intervals": [{"start": 1, "end": 5, "includeStart": False}]}, "disagrees"),   # wrong bound
        ("number_line", {"marks": [{"value": 9}]}, "off the line"),
        ("number_line", {"tick": 0.1}, "too many ticks"),
        ("scale_compare", {"logScale": False}, "logScale must be true"),
        ("trajectory", {"claimedRange": 50}, "does not match the physics"),
        ("trajectory", {"launchAngleDeg": 95}, "less than 90"),
        ("cutaway", {"thicknessUnit": None}, "need a thicknessUnit"),
        ("cutaway", {"layers": [{"id": "a", "label": "A"}, {"id": "a", "label": "B"}]}, "unique"),
        ("map_overlay", {"markers": [{"id": "p", "label": "Paris", "lat": 48.85, "lon": 2.35}]}, "outside the map"),
        ("map_overlay", {"highlightCountries": ["India"]}, "alpha-2"),
        ("map_overlay", {"bounds": [60, 40, 100, 5]}, "west, south, east, north"),
    ])
    def test_rejects(self, pattern, change, message):
        with pytest.raises(ValidationError) as err:
            validate_recipe(pattern, {**VALID[pattern], **change})
        assert message in str(err.value)

    def test_projectile_launched_from_height(self):
        r = validate_recipe("trajectory", {"title": "t", "initialSpeed": 10, "launchAngleDeg": 30, "launchHeight": 5})
        c = r.computed()
        assert c["maxHeight"] == pytest.approx(5 + 25 / (2 * 9.81))
        assert c["flightTime"] > 2 * 5 / 9.81  # longer than from the ground

    def test_cutaway_to_scale_only_with_every_thickness(self):
        assert validate_recipe("cutaway", VALID["cutaway"]).to_scale is True
        partial = {**VALID["cutaway"], "layers": [{"id": "c", "label": "Crust"}, {"id": "m", "label": "Mantle", "thickness": 2900}]}
        assert validate_recipe("cutaway", partial).to_scale is False

    def test_map_bounds_may_cross_the_date_line(self):
        validate_recipe("map_overlay", {"title": "Pacific", "bounds": [160, -50, -150, 10],
                                        "markers": [{"id": "f", "label": "Fiji", "lat": -17.7, "lon": 178.0},
                                                    {"id": "s", "label": "Samoa", "lat": -13.8, "lon": -172.1}]})


# ── Gating ───────────────────────────────────────────────────────────────────

def _plan(pattern):
    return VisualPlan(visualRequired=True, concept=VisualConcept(canonicalName="c", conceptKey="c"),
                      learningObjective="o", pedagogicalRole="explain", conceptProperties=ConceptProperties(),
                      recommendedModality="native_diagram", visualPattern=pattern)


class TestGating:
    @pytest.mark.parametrize("pattern", TEMPLATE_V2_PATTERNS)
    def test_new_templates_wait_for_the_flag(self, pattern):
        assert capability_fit(_plan(pattern), "NATIVE_RENDER") == 0.0
        assert capability_fit(_plan(pattern), "NATIVE_RENDER", extended_templates=True) == 0.9
        assert select_strategy(_plan(pattern), None, RouterFlags(native_render_enabled=True)) == "TEXT_ONLY"
        assert select_strategy(_plan(pattern), None, RouterFlags(native_render_enabled=True,
                                                                 extended_templates=True)) == "NATIVE_RENDER"

    def test_planner_offers_them_only_with_the_flag(self, monkeypatch):
        from app.services import visual_planner_service as planner
        assert "equation_reveal" not in planner.system_prompt(False)
        assert "equation_reveal" in planner.system_prompt(True) and "map_overlay:" in planner.system_prompt(True)
        monkeypatch.setattr(settings, "EVE_TEMPLATES_V2_ENABLED", False)
        assert planner.prompt_version() == planner.PLANNER_PROMPT_VERSION
        monkeypatch.setattr(settings, "EVE_TEMPLATES_V2_ENABLED", True)
        assert planner.prompt_version() == planner.PLANNER_PROMPT_VERSION_V2_TEMPLATES


class TestRecipeService:
    @pytest.mark.asyncio
    async def test_retry_is_told_what_was_wrong(self):
        from app.services import visual_recipe_service as rs
        bad = '{"pattern":"equation_reveal","title":"t","steps":[{"expression":"2x+3=7","explanation":"a"},{"expression":"x=5","explanation":"b"}]}'
        good = '{"pattern":"equation_reveal","title":"t","steps":[{"expression":"2x+3=7","explanation":"a"},{"expression":"x=2","explanation":"b"}]}'
        calls = AsyncMock(side_effect=[(bad, 1, 1, 0), (good, 1, 1, 0)])
        with patch.object(rs, "complete_text", new=calls), \
             patch.object(rs.eve_cost_governor_service, "record_text_spend", new=AsyncMock()):
            recipe = await rs.generate_recipe("equation_reveal", "Solve", "2x + 3 = 7 so x = 2", "solve it")
        assert recipe["steps"][1]["expression"] == "x=2"
        system, retry_prompt = calls.call_args_list[1].args[1], calls.call_args_list[1].args[2]
        assert "plain ASCII" in system
        assert "REJECTED" in retry_prompt and "does not follow" in retry_prompt

    def test_every_pattern_has_a_prompt_hint(self):
        from app.services.visual_recipe_service import _SCHEMA_HINTS
        assert set(_SCHEMA_HINTS) == set(PATTERN_SCHEMAS)


# ── Alt text and motion ──────────────────────────────────────────────────────

BASE_EXAMPLES = {
    "process_flow": {"title": "Make tea", "nodes": [{"label": "Boil"}, {"label": "Steep"}]},
    "cycle": {"title": "Water", "nodes": [{"label": "Rain"}, {"label": "Sea"}, {"label": "Cloud"}]},
    "cause_effect": {"title": "Heat", "nodes": [{"label": "Sun"}, {"label": "Warm"}]},
    "comparison": {"title": "Cells", "columns": [{"label": "Plant"}, {"label": "Animal"}]},
    "timeline": {"title": "WW2", "events": [{"when": "1939", "label": "Start"}]},
    "hierarchy": {"title": "Life", "nodes": [{"label": "Kingdom"}, {"label": "Phylum", "parentId": "k"}]},
    "part_to_whole": {"title": "Atom", "whole": "An atom", "parts": [{"label": "Proton"}, {"label": "Electron"}]},
    "before_after": {"title": "Melt", "before": {"label": "Ice"}, "after": {"label": "Water"}},
    "quantity_comparison": {"title": "Heights", "items": [{"label": "A", "value": 2, "unit": "m"}]},
    "progressive_sequence": {"title": "Steps", "steps": [{"label": "One"}, {"label": "Two"}]},
}


class TestPresentation:
    @pytest.mark.parametrize("pattern", list(BASE_PATTERNS) + list(TEMPLATE_V2_PATTERNS))
    def test_every_pattern_gets_alt_text(self, pattern):
        recipe = VALID.get(pattern) or BASE_EXAMPLES[pattern]
        text = present.alt_text(renderer_type=pattern, recipe=recipe, modality="native_diagram",
                                description=None, attribution=None)
        assert text and text.startswith(recipe["title"]) and len(text) <= present.ALT_MAX
        assert len(text) > len(recipe["title"]) + 5  # says something about the content

    def test_alt_text_reads_the_maths(self):
        assert "2x + 3 = 7 becomes 2x = 4 becomes x = 2" in present.alt_text(
            renderer_type="equation_reveal", recipe=VALID["equation_reveal"], modality=None,
            description=None, attribution=None)
        assert "solutions of x > -1" in present.alt_text(
            renderer_type="number_line", recipe=VALID["number_line"], modality=None, description=None, attribution=None)

    def test_images_use_the_brief_and_attribution(self):
        text = present.alt_text(renderer_type=None, recipe=None, modality="generated_image",
                                description="a heart pumping blood", attribution=None)
        assert text == "AI-generated illustration: a heart pumping blood."
        text = present.alt_text(renderer_type=None, recipe=None, modality="retrieved_image",
                                description="an aurora", attribution="Jane, CC BY 4.0")
        assert text == "Photo: an aurora. Jane, CC BY 4.0"

    @pytest.mark.parametrize("kw,kind", [
        (dict(renderer_type=None, recipe=None, modality="retrieved_image", pedagogical_role="hook"), "pan_zoom"),
        (dict(renderer_type=None, recipe=None, modality="retrieved_image", pedagogical_role="compare"), "none"),
        (dict(renderer_type="cycle", recipe={"progressiveReveal": True}, modality="native_diagram",
              pedagogical_role="explain"), "reveal"),
        (dict(renderer_type="cycle", recipe={"progressiveReveal": False}, modality="native_diagram",
              pedagogical_role="explain"), "none"),
        (dict(renderer_type="trajectory", recipe={}, modality="native_diagram", pedagogical_role="explain"), "trace"),
        (dict(renderer_type="plot", recipe={}, modality="native_diagram", pedagogical_role="explain"), "none"),
    ])
    def test_motion_always_has_a_static_variant(self, kw, kind):
        m = present.motion(**kw)
        assert m["kind"] == kind and m["reduced"] == "static"


class TestEndpoint:
    def test_ready_visual_carries_alt_text_and_motion(self, monkeypatch):
        from fastapi.testclient import TestClient

        from app.core.auth import get_active_acting_uid
        from app.main import app
        monkeypatch.setattr(settings, "EVE_QA_ENABLED", False)
        app.dependency_overrides[get_active_acting_uid] = lambda: ("u1", "u1")
        monkeypatch.setattr("app.api.v1.endpoints.journeys.assert_can_read_journey", lambda uid, jid: None)
        row = {"selected_strategy": "NATIVE_RENDER", "execution_status": "ready", "vlo_id": "v1",
               "modality": "native_diagram", "renderer_type": "equation_reveal", "recipe": VALID["equation_reveal"],
               "pedagogical_role": "explain", "vlo_status": "active", "qa_verdict": None,
               "visual_description": "solve", "asset_url": None, "asset_type": None, "asset_attribution": None,
               "asset_license_type": None, "asset_source_name": None}
        try:
            with patch("app.api.v1.endpoints.journeys.get_step_visual_row", return_value=row):
                body = TestClient(app).get("/api/v1/journeys/j1/steps/s1/visual").json()
        finally:
            app.dependency_overrides.clear()
        assert body["alt_text"].startswith("Solve. Worked steps:")
        assert body["motion"] == {"kind": "reveal", "step_ms": 900, "reduced": "static"}


class TestAdminTemplatePreview:
    @pytest.fixture
    def client(self):
        from fastapi.testclient import TestClient

        from app.core.auth import get_admin_user
        from app.main import app
        app.dependency_overrides[get_admin_user] = lambda: "admin-1"
        yield TestClient(app)
        app.dependency_overrides.clear()

    @pytest.mark.parametrize("pattern", TEMPLATE_V2_PATTERNS)
    def test_valid_recipe_returns_alt_text_and_motion(self, client, pattern):
        r = client.post("/api/v1/admin/eve/templates/preview", json={"pattern": pattern, "recipe": VALID[pattern]})
        assert r.status_code == 200
        body = r.json()
        assert body["pattern"] == pattern and body["recipe"]["pattern"] == pattern
        assert body["alt_text"] and body["motion"]["reduced"] == "static"

    def test_trajectory_traces(self, client):
        r = client.post("/api/v1/admin/eve/templates/preview", json={"pattern": "trajectory", "recipe": VALID["trajectory"]})
        assert r.json()["motion"]["kind"] == "trace"

    def test_bad_maths_is_refused(self, client):
        bad = {**VALID["equation_reveal"], "steps": [{"expression": "2x + 3 = 7", "explanation": "a"},
                                                     {"expression": "x = 5", "explanation": "b"}]}
        r = client.post("/api/v1/admin/eve/templates/preview", json={"pattern": "equation_reveal", "recipe": bad})
        assert r.status_code == 422 and r.json()["detail"]["error"] == "invalid_recipe"
        assert "does not follow" in r.json()["detail"]["message"]

    def test_unknown_pattern(self, client):
        r = client.post("/api/v1/admin/eve/templates/preview", json={"pattern": "hologram", "recipe": {}})
        assert r.status_code == 404

    def test_admin_only(self):
        from fastapi.testclient import TestClient

        from app.main import app
        r = TestClient(app).post("/api/v1/admin/eve/templates/preview", json={"pattern": "plot", "recipe": {}})
        assert r.status_code in (401, 403)
