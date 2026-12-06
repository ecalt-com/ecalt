"""Live check of the EVE Phase 4 recipe templates against the configured
recipe model (plans/eve-visual-engine). Each lesson must produce a recipe
that passes its schema, maths and data checks (one retry allowed, as in
production). Costs about a cent; writes nothing.

    cd backend && .venv/bin/python scripts/eval_eve_templates.py
"""
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import visual_recipe_service as rs  # noqa: E402

LESSONS = [
    ("equation_reveal", "Solving a linear equation",
     "To solve 3x - 5 = 10, add 5 to both sides to get 3x = 15, then divide both sides by 3 to get x = 5.",
     "the steps solving 3x - 5 = 10"),
    ("equation_reveal", "Rearranging Ohm's law",
     "Ohm's law says V = I R. To find the current, divide both sides by R: I = V / R. To find the resistance, R = V / I.",
     "rearranging V = IR for I"),
    ("plot", "Graphing a parabola",
     "The graph of y = x^2 - 4 is a parabola opening upwards. It crosses the x-axis at x = -2 and x = 2 and has its "
     "lowest point (vertex) at (0, -4).",
     "the parabola y = x^2 - 4 with its roots and vertex marked"),
    ("number_line", "Inequalities on a number line",
     "The inequality x >= 2 means x can be 2 or any number greater than 2. On a number line we draw a closed dot at 2 "
     "and shade everything to the right.",
     "x >= 2 on a number line"),
    ("scale_compare", "How big is the universe?",
     "A human is about 1.7 metres tall. Mount Everest is about 8,849 metres high. Earth's diameter is about "
     "12,742 kilometres (12,742,000 metres). The Sun's diameter is about 1,391,000 kilometres.",
     "a human, Everest, Earth and the Sun compared by size"),
    ("trajectory", "Projectile motion",
     "A ball is kicked from the ground at 15 m/s at an angle of 30 degrees. Ignoring air resistance and taking "
     "g = 9.81 m/s^2, it stays in the air for about 1.53 seconds and lands about 19.9 metres away.",
     "the path of the kicked ball"),
    ("cutaway", "Layers of the Earth",
     "Earth has four main layers. The crust is the thin outer layer, 5 to 70 km thick. Below it is the mantle, about "
     "2,900 km thick. Then the liquid outer core, about 2,200 km thick, and the solid inner core, with a radius of "
     "about 1,220 km.",
     "a cutaway of Earth's layers"),
    ("map_overlay", "The Nile",
     "The Nile flows north through eleven countries and reaches the Mediterranean in Egypt. Major cities on the Nile "
     "include Cairo in Egypt and Khartoum in Sudan, where the White Nile and Blue Nile meet.",
     "Egypt and Sudan with Cairo and Khartoum marked"),
]


async def main() -> int:
    failures = 0
    real = rs.complete_text
    attempts: list[int] = []

    async def counting(*a, **k):
        attempts[-1] += 1
        return await real(*a, **k)

    with patch.object(rs, "complete_text", new=counting), \
         patch.object(rs.eve_cost_governor_service, "record_text_spend", new=AsyncMock()):
        for pattern, title, content, description in LESSONS:
            attempts.append(0)
            recipe = await rs.generate_recipe(pattern, title, content, description)
            ok = recipe is not None
            failures += not ok
            summary = json.dumps(recipe)[:260] if recipe else "no valid recipe"
            print(f"{'PASS' if ok else 'FAIL'}  {pattern} / {title} (attempts {attempts[-1]}): {summary}")
    print(f"\n{len(LESSONS) - failures}/{len(LESSONS)} produced a valid recipe; "
          f"{sum(a == 1 for a in attempts)} on the first attempt")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
