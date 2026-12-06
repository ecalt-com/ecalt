"""Live check of EVE Phase 3 routing against the configured models
(plans/eve-visual-engine). Costs well under a cent; writes nothing.

    cd backend && .venv/bin/python scripts/eval_eve_routing.py

1. Planner v5 brief fields: does `factual` come out right, and where does the
   ladder send each step?
2. Own-asset reuse: does the vision check stop a similar-but-wrong image?
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from unittest.mock import AsyncMock, patch  # noqa: E402

from app.models.visual_schemas import finalize_brief  # noqa: E402
from app.services import eve_routing_service as routing  # noqa: E402
from app.services.visual_planner_service import plan_visual  # noqa: E402
from app.services.visual_router_service import RouterFlags, build_ladder  # noqa: E402

ALL_ON = RouterFlags(True, True, True, True)

# (title, content, grade band, expected factual, expected first strategy or None to just print)
STEPS = [
    ("How photosynthesis works",
     "Plants take in carbon dioxide and water. Using light energy captured by chlorophyll, they make glucose "
     "and release oxygen. The process has two stages: the light-dependent reactions and the Calvin cycle.",
     "teens", True, "NATIVE_RENDER"),
    ("What the aurora looks like",
     "Auroras are shimmering curtains of green, sometimes red or purple, light seen near the poles at night, "
     "caused by charged particles from the Sun hitting the upper atmosphere.",
     "adults", True, "RETRIEVE_LICENSED_ASSET"),
    ("A story starter: the lighthouse keeper",
     "Imagine you are a lighthouse keeper on a stormy night. Write the opening paragraph of a story about "
     "what you see from the top of the tower. Focus on mood and atmosphere.",
     "adults", False, None),
]

WIKI = "https://upload.wikimedia.org/wikipedia/commons/"
OWN = [
    # (candidate image, its modality, NEW brief, should reuse?)
    (WIKI + "1/13/Redbloodcells.jpg", "retrieved_image", "red blood cells under a microscope", True),
    ("https://thumb.wikimedia.org/wikipedia/commons/thumb/f/f2/Neutrophil_with_anthrax_copy.jpg/"
     "960px-Neutrophil_with_anthrax_copy.jpg", "retrieved_image", "red blood cells under a microscope", False),
    ("https://thumb.wikimedia.org/wikipedia/commons/thumb/d/d3/Aurora_borealis_over_Eielson_Air_Force_Base%2C_"
     "Alaska.jpg/960px-Aurora_borealis_over_Eielson_Air_Force_Base%2C_Alaska.jpg", "retrieved_image",
     "green northern lights in the night sky", True),
]


async def main() -> int:
    failures = 0
    print("Planner v5 briefs")
    for title, content, band, factual, first in STEPS:
        plan = finalize_brief(await plan_visual(title, content, title, band), band)
        ladder = [o.strategy for o in build_ladder(plan, ALL_ON)]
        ok = plan.factual == factual and (first is None or (ladder[:1] == [first]))
        failures += not ok
        print(f"  {'PASS' if ok else 'FAIL'}  {title}: factual={plan.factual} (want {factual}) "
              f"modality={plan.recommendedModality} pattern={plan.visualPattern} gen={plan.generationAllowed} "
              f"ladder={ladder} facts={plan.sourceFacts[:3]}")

    print("Own-asset verification")
    with patch.object(routing.governor, "record_text_spend", new=AsyncMock()):
        for url, modality, brief, want in OWN:
            got = await routing.verify_own_asset({"modality": modality, "asset_url": url}, brief, "adults")
            failures += got != want
            print(f"  {'PASS' if got == want else 'FAIL'}  {url.rsplit('/', 1)[-1][:50]} for {brief!r}: "
                  f"reuse={got} (want {want})")
    total = len(STEPS) + len(OWN)
    print(f"\n{total - failures}/{total} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
