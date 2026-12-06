"""Live check of the EVE Phase 5 freshness layer (plans/eve-visual-engine):
real Wikipedia sources and the configured extraction model. Writes nothing.

For each source: fetch, extract facts, and check that
- every accepted fact's value is in the source (grounding),
- a second extraction with the first run's facts as KNOWN FACTS reuses keys,
- a simulated change to one number in the source is found as a change of
  that fact only.

    cd backend && .venv/bin/python scripts/eval_eve_freshness.py
"""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import eve_freshness_service as fresh  # noqa: E402

SOURCES = [("Mountains", "Mount Everest"), ("Solar System", "Jupiter"), ("Human body", "Human heart")]


async def main() -> int:
    failures, total_cents = 0, 0.0
    with patch("app.services.eve_cost_governor_service.record_text_spend", new=AsyncMock()):
        for title, ref in SOURCES:
            text = await fresh.fetch_source("wikipedia", ref)
            if not text:
                print(f"FAIL  {ref}: unreachable")
                failures += 1
                continue
            facts, cents = await fresh.extract_facts(title, text, [])
            total_cents += cents
            grounded = all(fresh.value_in_text(f.value, text) for f in facts)
            numeric = next((f for f in facts if fresh._numbers(f.value) and f.value in text), None)
            known = [{"fact_key": f.key, "statement": f.statement} for f in facts]
            again, cents2 = await fresh.extract_facts(title, text, known)
            total_cents += cents2
            reused = len({f.key for f in again} & {f.key for f in facts}) / max(1, len(again))
            changed_ok, note = True, "no numeric fact to change"
            if numeric:
                import re
                new_txt = re.sub(r"\d+", lambda m: str(int(m.group(0)) + 7), numeric.value, count=1)
                changed_text = text.replace(numeric.value, new_txt)
                after, cents3 = await fresh.extract_facts(title, changed_text, known)
                total_cents += cents3
                before = {f.key: f.value for f in facts}
                # The production rule (apply_facts): changed only when the old value is gone from the text.
                diffs = [f.key for f in after if f.key in before
                         and fresh.normalize(before[f.key]) != fresh.normalize(f.value)
                         and not fresh.phrase_in_text(before[f.key], changed_text)]
                changed_ok = diffs == [numeric.key]
                note = f"changed {numeric.key} {numeric.value!r} -> {new_txt!r}; detected {diffs}"
            ok = bool(facts) and grounded and reused >= 0.7 and changed_ok
            failures += not ok
            print(f"{'PASS' if ok else 'FAIL'}  {ref}: {len(facts)} facts, grounded={grounded}, "
                  f"keys reused {reused:.0%}; {note}")
            for f in facts[:4]:
                print(f"        {f.key} = {f.value!r}  terms={f.terms}")
    print(f"\n{len(SOURCES) - failures}/{len(SOURCES)} passed; model cost {total_cents:.4f} cents")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
