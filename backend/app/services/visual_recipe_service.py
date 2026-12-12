"""Visual Intelligence Layer — Phase 2: recipe generation for native renderers.

Turns a VisualPlan's chosen pattern plus the step's own lesson content into a
structured, schema-validated recipe (spec section 11) a future renderer can
draw deterministically. Still "generate instructions, not pixels" (spec
section 1) — the LLM only ever produces typed JSON, never markup or
executable code, and nothing becomes a VLO until it validates against its
pattern's schema (visual_recipe_schemas.validate_recipe).
"""
import logging

from app.models.visual_recipe_schemas import validate_recipe
from app.services.ai_service import _loads_ai_json
from app.services import eve_cost_governor_service
from app.services.provider_service import complete_text

logger = logging.getLogger(__name__)

RECIPE_PROMPT_VERSION = 1

_SYSTEM_PROMPT_TEMPLATE = """\
You are ECALT's Visual Recipe Generator. You do not draw anything or write \
HTML/SVG/JavaScript -- you extract the structured data a deterministic \
renderer needs to draw a "{pattern}" diagram from the lesson content below.

Rules:
- Every id/label must be grounded in a real term from the supplied content \
-- never invent facts, numbers, or relationships that are not present in it.
- Keep labels short (under 8 words) and free of markdown formatting.
- Return ONLY a valid JSON object matching this exact structure -- no \
markdown, no explanation, no extra keys:
{schema_hint}"""

_SCHEMA_HINTS: dict[str, str] = {
    "process_flow": '{"pattern":"process_flow","title":"...","nodes":[{"id":"...","label":"...","role":"input|process|output"}],"connections":[{"from":"...","to":"..."}],"progressiveReveal":true}',
    "cycle": '{"pattern":"cycle","title":"...","nodes":[{"id":"...","label":"..."}],"connections":[{"from":"...","to":"..."}],"progressiveReveal":true,"looping":true}',
    "cause_effect": '{"pattern":"cause_effect","title":"...","nodes":[{"id":"...","label":"...","role":"cause|mechanism|effect"}],"connections":[{"from":"...","to":"..."}]}',
    "comparison": '{"pattern":"comparison","title":"...","columns":[{"id":"...","label":"...","items":["..."]}]}',
    "timeline": '{"pattern":"timeline","title":"...","events":[{"id":"...","label":"...","when":"..."}],"progressiveReveal":true}',
    "hierarchy": '{"pattern":"hierarchy","title":"...","nodes":[{"id":"...","label":"...","parentId":"... or null"}]}',
    "part_to_whole": '{"pattern":"part_to_whole","title":"...","whole":"...","parts":[{"id":"...","label":"...","description":"..."}]}',
    "before_after": '{"pattern":"before_after","title":"...","before":{"label":"...","description":"..."},"after":{"label":"...","description":"..."}}',
    "quantity_comparison": '{"pattern":"quantity_comparison","title":"...","items":[{"id":"...","label":"...","value":0,"unit":"..."}]}',
    "progressive_sequence": '{"pattern":"progressive_sequence","title":"...","steps":[{"id":"...","label":"...","content":"..."}],"autoPlay":false}',
    # EVE Phase 4 templates
    "equation_reveal": '{"pattern":"equation_reveal","title":"...","steps":[{"expression":"2x + 3 = 7","explanation":"..."},{"expression":"2x = 4","explanation":"..."}]}',
    "plot": '{"pattern":"plot","title":"...","xLabel":"...","yLabel":"...","xRange":[-5,5],"yRange":[0,25] or null,"series":[{"id":"...","label":"...","kind":"function","expression":"x^2"} or {"id":"...","label":"...","kind":"points","points":[[0,1],[1,2]]}],"annotations":[{"x":2,"y":4,"label":"...","onSeries":"series id or null"}]}',
    "number_line": '{"pattern":"number_line","title":"...","min":-5,"max":5,"tick":1,"marks":[{"value":0,"label":"...","style":"closed|open"}],"intervals":[{"start":-1,"end":5,"includeStart":false,"includeEnd":true,"label":"..."}],"inequality":"x > -1 or null"}',
    "scale_compare": '{"pattern":"scale_compare","title":"...","unit":"m","items":[{"id":"...","label":"...","value":1.5}],"logScale":false}',
    "trajectory": '{"pattern":"trajectory","title":"...","initialSpeed":20,"launchAngleDeg":45,"launchHeight":0,"gravity":9.81,"claimedRange":null,"claimedMaxHeight":null,"claimedFlightTime":null}',
    "cutaway": '{"pattern":"cutaway","title":"...","subject":"...","layers":[{"id":"...","label":"...","description":"...","thickness":null}],"thicknessUnit":null}',
    "map_overlay": '{"pattern":"map_overlay","title":"...","bounds":[west,south,east,north],"highlightCountries":["IN"],"markers":[{"id":"...","label":"...","lat":28.61,"lon":77.21}]}',
}

# Extra rules per template; the schema checks the maths, so the model must
# write it in the grammar app/services/visual_math.py parses.
_TEMPLATE_RULES: dict[str, str] = {
    "equation_reveal": (
        "- Write maths as plain ASCII: * or juxtaposition for multiply, / divide, ^ power, sqrt(), sin(), ln(), "
        "pi. No LaTeX, no words inside expressions, single-letter variables only.\n"
        "- Every step must be mathematically equivalent to the one before (same solutions). "
        "Steps are either all equations (with one =) or all expressions."
    ),
    "plot": (
        "- Function expressions use only x, in plain ASCII (x^2, 2*x + 1, sin(x)).\n"
        "- An annotation with onSeries must lie exactly on that series (y = f(x))."
    ),
    "number_line": (
        "- If you give an inequality (one variable, e.g. \"-1 < x <= 3\"), the intervals must shade exactly its "
        "solutions; use open ends for < and >. Use the line's min/max for an end that continues."
    ),
    "scale_compare": "- One unit for every item. Set logScale true when the largest value is over 1000 times the smallest.",
    "trajectory": (
        "- Only set claimedRange / claimedMaxHeight / claimedFlightTime to numbers the lesson itself states; "
        "they must match ideal projectile physics (no air resistance)."
    ),
    "cutaway": "- Layers go from the outermost to the innermost.",
    "map_overlay": "- Coordinates in decimal degrees. Every marker must fall inside bounds.",
}


async def generate_recipe(pattern: str, step_title: str, content: str, visual_description: str) -> dict | None:
    """Returns a schema-validated recipe dict (aliases applied, e.g.
    "from"/"to"), or None if generation/validation fails. Callers must treat
    None as "fall back to a cheaper strategy", never as a hard error (spec
    section 27: renderer failure -> text remains usable)."""
    schema_hint = _SCHEMA_HINTS.get(pattern)
    if schema_hint is None:
        return None

    system = _SYSTEM_PROMPT_TEMPLATE.format(pattern=pattern, schema_hint=schema_hint)
    if pattern in _TEMPLATE_RULES:
        system = system.replace("- Return ONLY", _TEMPLATE_RULES[pattern] + "\n- Return ONLY", 1)
    user = (
        f"LESSON: {step_title}\n\n"
        f"WHAT THE VISUAL SHOULD SHOW: {visual_description}\n\n"
        f"CONTENT:\n{content[:4000]}"
    )

    # One retry: LLM structured-output misses (a wrong-case enum value, an
    # extra key, a truncated response) are common enough on a first attempt
    # that giving up immediately downgrades a NATIVE_RENDER-worthy step to
    # TEXT_ONLY more often than necessary -- same "try twice" pattern
    # ai_service.warm_journey_steps() already uses for step content.
    prompt = user
    for attempt in (1, 2):
        try:
            raw, in_tok, out_tok, _ = await complete_text("visual_recipe", system, prompt, max_tokens=700, reasoning_effort="low")
            await eve_cost_governor_service.record_text_spend("A", "visual_recipe", in_tok, out_tok)
            data = _loads_ai_json(raw)
            validated = validate_recipe(pattern, data)
            return validated.model_dump(by_alias=True)
        except Exception as e:
            logger.warning(
                "visual recipe generation failed for pattern=%s step=%r attempt=%d",
                pattern, step_title, attempt, exc_info=True,
            )
            # EVE Phase 4: say what failed (e.g. "step 3 does not follow from
            # step 2") so the retry can fix it instead of guessing.
            prompt = f"{user}\n\nYOUR PREVIOUS ANSWER WAS REJECTED: {str(e)[:400]}\nFix it and return the JSON again."
    return None
