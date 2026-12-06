"""EVE Phase 4: alt text and motion for every served visual
(plans/eve-visual-engine, blueprint T3 and accessibility).

Alt text is built in code from the recipe's own data (no model call), so it
always says exactly what the diagram shows. Images use the brief they were
chosen for, plus the attribution.

Motion (T3) is a client-side hint: a still with a slow pan/zoom, or a step
reveal for sequence diagrams. Every hint carries `reduced: "static"`: under
prefers-reduced-motion the client shows the final frame with no movement.
"""
from typing import Any

ALT_MAX = 300


def _join(items: list[str], limit: int = 6) -> str:
    items = [str(i) for i in items if i]
    more = len(items) - limit
    text = ", ".join(items[:limit])
    return f"{text} and {more} more" if more > 0 else text


def _labels(nodes: list[dict] | None) -> list[str]:
    return [n.get("label", "") for n in nodes or []]


def _num(v: Any) -> str:
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return str(v)


def _recipe_alt(pattern: str, r: dict) -> str:
    title = r.get("title") or "Diagram"
    if pattern == "process_flow":
        return f"{title}. Process diagram: {' then '.join(_labels(r.get('nodes'))[:8])}."
    if pattern == "cycle":
        return f"{title}. Cycle diagram: {' then '.join(_labels(r.get('nodes')))}, then back to the start."
    if pattern == "cause_effect":
        return f"{title}. Cause and effect: {' leads to '.join(_labels(r.get('nodes')))}."
    if pattern == "comparison":
        cols = r.get("columns") or []
        return f"{title}. Comparison of {_join([c.get('label') for c in cols])}."
    if pattern == "timeline":
        events = [f"{e.get('when')}: {e.get('label')}" for e in r.get("events") or []]
        return f"{title}. Timeline: {_join(events)}."
    if pattern == "hierarchy":
        roots = [n.get("label") for n in r.get("nodes") or [] if not n.get("parentId")]
        return f"{title}. Hierarchy with {len(r.get('nodes') or [])} items, top level: {_join(roots)}."
    if pattern == "part_to_whole":
        return f"{title}. {r.get('whole')} is made of {_join(_labels(r.get('parts')))}."
    if pattern == "before_after":
        b, a = r.get("before") or {}, r.get("after") or {}
        return f"{title}. Before: {b.get('label')}. After: {a.get('label')}."
    if pattern in ("quantity_comparison", "scale_compare"):
        unit = r.get("unit")
        items = [f"{i.get('label')} {_num(i.get('value'))}{' ' + (i.get('unit') or unit) if (i.get('unit') or unit) else ''}"
                 for i in r.get("items") or []]
        scale = " on a logarithmic scale" if r.get("logScale") else ""
        return f"{title}. Size comparison{scale}: {_join(items)}."
    if pattern == "progressive_sequence":
        return f"{title}. {len(r.get('steps') or [])} steps: {_join(_labels(r.get('steps')))}."
    if pattern == "equation_reveal":
        steps = [s.get("expression") for s in r.get("steps") or []]
        return f"{title}. Worked steps: {' becomes '.join(steps)}."
    if pattern == "plot":
        series = [s.get("label") + (f" (y = {s['expression']})" if s.get("expression") else "")
                  for s in r.get("series") or []]
        x = r.get("xRange") or [None, None]
        notes = [a.get("label") for a in r.get("annotations") or []]
        extra = f" Marked: {_join(notes)}." if notes else ""
        return (f"{title}. Graph of {r.get('yLabel')} against {r.get('xLabel')} from {_num(x[0])} to {_num(x[1])}: "
                f"{_join(series)}.{extra}")
    if pattern == "number_line":
        if r.get("inequality"):
            body = f"shading the solutions of {r['inequality']}"
        else:
            body = "marking " + _join([_num(m.get("value")) + (f" ({m['label']})" if m.get("label") else "")
                                       for m in r.get("marks") or []])
        return f"{title}. Number line from {_num(r.get('min'))} to {_num(r.get('max'))}, {body}."
    if pattern == "trajectory":
        return (f"{title}. Path of a projectile launched at {_num(r.get('initialSpeed'))} m/s and "
                f"{_num(r.get('launchAngleDeg'))} degrees, rising and falling in a curve.")
    if pattern == "cutaway":
        return f"{title}. Cutaway of {r.get('subject')}, outside to inside: {_join(_labels(r.get('layers')), 8)}."
    if pattern == "map_overlay":
        places = [m.get("label") for m in r.get("markers") or []] + list(r.get("highlightCountries") or [])
        return f"{title}. Map showing {_join(places)}."
    return f"{title}."


def alt_text(*, renderer_type: str | None, recipe: dict | None, modality: str | None,
             description: str | None, attribution: str | None) -> str | None:
    if renderer_type and recipe:
        text = _recipe_alt(renderer_type, recipe)
    elif modality in ("retrieved_image", "generated_image"):
        kind = "AI-generated illustration" if modality == "generated_image" else "Photo"
        text = f"{kind}: {description}." if description else f"{kind}."
        if attribution:
            text += f" {attribution}"
    else:
        return None
    return " ".join(text.split())[:ALT_MAX]


_REVEAL_PATTERNS = {"process_flow", "cycle", "timeline", "progressive_sequence", "equation_reveal", "cutaway"}


def motion(*, renderer_type: str | None, recipe: dict | None, modality: str | None,
           pedagogical_role: str | None) -> dict:
    """T3 client-side motion hint. Never required to understand the visual."""
    if modality in ("retrieved_image", "generated_image"):
        # A slow pan/zoom draws the eye on a hook or anchor still; elsewhere keep it still.
        if pedagogical_role in ("hook", "anchor", "demonstrate"):
            return {"kind": "pan_zoom", "duration_ms": 8000, "reduced": "static"}
        return {"kind": "none", "reduced": "static"}
    if renderer_type in _REVEAL_PATTERNS and (recipe or {}).get("progressiveReveal", True):
        return {"kind": "reveal", "step_ms": 900, "reduced": "static"}
    if renderer_type == "trajectory":
        return {"kind": "trace", "duration_ms": 3000, "reduced": "static"}
    return {"kind": "none", "reduced": "static"}
