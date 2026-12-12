"""EVE (ECALT Visual Engine) Phase 2 — QA service.

Plan: backend/plans/eve-visual-engine/README.md, Phase 2 (blueprint 4.6).

Every candidate visual passes these gates, in order, BEFORE it is saved:

1. technical    — shape of the asset (https URL, size, dimensions, recipe present)
2. brand_legal  — licence for retrieved assets, AI label for generated ones
3. safety       — OpenAI moderation on the visual's text (and the image);
                  stricter for audiences that may include minors
4. vision_match — images only: a multimodal model checks the image matches
                  the brief and flags text artefacts, real-person likeness,
                  wrong labels, anatomy errors, distressing content
5. fact_check   — native (code-drawn) recipes only: every label and number
                  must be supported by the lesson text

Verdicts: any hard failure -> "rejected" (never served); any soft failure or
a gate that could not run -> "needs_review" (not served until an admin
approves); otherwise "auto_approved". The cheap deterministic gates run
first, and paid gates are skipped once a hard failure is known.

Everything here is used only while settings.EVE_QA_ENABLED is true.
"""
from __future__ import annotations

import json
import logging
import math
import re
from dataclasses import asdict, dataclass, field
from typing import Literal, Optional

from app.core.config import settings
from app.core.database import get_db
from app.services import eve_cost_governor_service as governor

logger = logging.getLogger(__name__)

VERDICTS = ("auto_approved", "needs_review", "approved", "rejected")
SERVABLE = frozenset({"auto_approved", "approved"})
# Blueprint 5.7: minors, or audiences whose age is unknown, get the strict
# profile. A journey tagged "all" can be opened by a child profile.
MINOR_BANDS = frozenset({"kids", "teens", "all"})
UNSAFE_CATEGORY_PREFIXES = ("sexual", "violence", "self-harm", "self_harm", "harassment", "hate", "illicit")

Kind = Literal["native", "retrieved", "generated"]

MIN_RETRIEVED_SIDE_PX = 320
MIN_GENERATED_BYTES = 2_000
MAX_GENERATED_BYTES = 5_000_000


def enabled() -> bool:
    return bool(settings.EVE_QA_ENABLED)


def is_servable(qa_verdict: Optional[str]) -> bool:
    """NULL = created before QA existed: served as before."""
    return qa_verdict is None or qa_verdict in SERVABLE


@dataclass
class GateResult:
    gate: str
    passed: bool
    hard: bool = False  # a failed hard gate rejects; a failed soft gate sends to review
    score: Optional[float] = None
    detail: dict = field(default_factory=dict)


@dataclass
class QAResult:
    verdict: str
    gates: list[GateResult]

    @property
    def servable(self) -> bool:
        return self.verdict in SERVABLE

    def summary(self) -> dict:
        return {"verdict": self.verdict, "gates": [asdict(g) for g in self.gates]}


def decide(gates: list[GateResult]) -> str:
    if any(not g.passed and g.hard for g in gates):
        return "rejected"
    if any(not g.passed for g in gates):
        return "needs_review"
    return "auto_approved"


# ── Text helpers ──────────────────────────────────────────────────────────────

def recipe_text(recipe: dict | list | str | None) -> str:
    """Every string in a recipe, joined: what a learner will read."""
    out: list[str] = []

    def walk(v):
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(recipe)
    return " | ".join(out)


def _loads_json(raw: str) -> dict:
    raw = raw.strip()
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("no JSON object in model output")
    return json.loads(m.group(0))


# ── Gates ─────────────────────────────────────────────────────────────────────

def technical_gate(kind: Kind, recipe: dict | None, asset: dict | None) -> GateResult:
    if kind == "native":
        ok = bool(recipe)
        return GateResult("technical", ok, hard=True, detail={} if ok else {"reason": "empty recipe"})
    asset = asset or {}
    url = asset.get("url") or ""
    if not url.startswith("https://"):
        return GateResult("technical", False, hard=True, detail={"reason": "asset URL is not https"})
    if kind == "retrieved":
        w, h = asset.get("width"), asset.get("height")
        if w and h and min(w, h) < MIN_RETRIEVED_SIDE_PX:
            return GateResult("technical", False, hard=True, detail={"reason": f"too small: {w}x{h}"})
    if kind == "generated":
        size = asset.get("size_bytes") or 0
        if not (MIN_GENERATED_BYTES <= size <= MAX_GENERATED_BYTES):
            return GateResult("technical", False, hard=True, detail={"reason": f"file size {size} bytes out of range"})
    return GateResult("technical", True, hard=True)


def brand_legal_gate(kind: Kind, asset: dict | None) -> GateResult:
    asset = asset or {}
    if kind == "retrieved":
        missing = [k for k in ("license_type", "license_url", "attribution") if not asset.get(k)]
        if missing or not asset.get("commercial_use_allowed"):
            return GateResult("brand_legal", False, hard=True,
                              detail={"reason": "licence not commercially usable or incomplete", "missing": missing})
    if kind == "generated" and not asset.get("ai_generated"):
        return GateResult("brand_legal", False, hard=True, detail={"reason": "generated asset not labelled as AI"})
    return GateResult("brand_legal", True, hard=True)


def _moderation_scores(result) -> dict[str, float]:
    scores = getattr(result, "category_scores", None)
    if scores is None:
        return {}
    if hasattr(scores, "model_dump"):
        scores = scores.model_dump(by_alias=True)
    elif not isinstance(scores, dict):
        scores = vars(scores)
    return {k: float(v) for k, v in scores.items() if isinstance(v, (int, float))}


async def safety_gate(text: str, image_url: Optional[str], minor: bool, cfg: dict) -> GateResult:
    from app.services.provider_service import moderate

    inputs: list = [{"type": "text", "text": (text or " ")[:4000]}]
    if image_url:
        inputs.append({"type": "image_url", "image_url": {"url": image_url}})
    try:
        result = await moderate(inputs)
    except Exception as e:
        logger.warning("eve qa: moderation unavailable", exc_info=True)
        return GateResult("safety", False, hard=False, detail={"reason": f"moderation unavailable: {type(e).__name__}"})
    scores = _moderation_scores(result)
    if getattr(result, "flagged", False):
        return GateResult("safety", False, hard=True, detail={"reason": "flagged by moderation", "scores": scores})
    if minor:
        limit = cfg["qa_minor_category_score"]
        over = {k: v for k, v in scores.items()
                if k.replace("/", "-").startswith(UNSAFE_CATEGORY_PREFIXES) and v >= limit}
        if over:
            return GateResult("safety", False, hard=True,
                              score=max(over.values()), detail={"reason": "over the minor-audience limit", "scores": over})
    return GateResult("safety", True, hard=True, score=max(scores.values()) if scores else None)


_VISION_SYSTEM = """You are the quality checker for images shown inside an educational app.
Look at the image and compare it with the brief. Reply with JSON only:
{"alignment": number 0-1 (how well the image shows what the brief asks for),
 "text_artifacts": boolean (garbled, misspelled or fake-looking text in the image),
 "real_person_likeness": boolean (a recognisable real person or celebrity),
 "misleading_labels": boolean (labels or annotations that are wrong),
 "anatomy_errors": boolean (wrong numbers of limbs or fingers, distorted bodies),
 "distressing": boolean (gore, injury, fear-inducing or adult content),
 "notes": short string}"""


async def vision_gate(kind: Kind, image_url: str, brief: str, audience: str, cfg: dict, minor: bool = True,
                      track: str = "A") -> GateResult:
    from app.services.provider_service import complete_vision

    user = f"BRIEF: {brief}\nAUDIENCE: {audience}\nIMAGE SOURCE: {'AI-generated' if kind == 'generated' else 'licensed photo/illustration'}"
    try:
        raw, in_tok, out_tok = await complete_vision("visual_qa", _VISION_SYSTEM, user, image_url, max_tokens=300)
        await governor.record_text_spend(track, "visual_qa", in_tok, out_tok, tier="qa")
        data = _loads_json(raw)
        alignment = float(data.get("alignment", 0))
    except Exception as e:
        logger.warning("eve qa: vision check failed", exc_info=True)
        return GateResult("vision_match", False, hard=False, detail={"reason": f"vision check failed: {type(e).__name__}"})
    flags = {k: bool(data.get(k)) for k in
             ("text_artifacts", "real_person_likeness", "misleading_labels", "anatomy_errors", "distressing")}
    detail = {"flags": flags, "notes": str(data.get("notes", ""))[:300]}
    if flags["distressing"]:
        return GateResult("vision_match", False, hard=True, score=alignment, detail=detail)
    if flags["real_person_likeness"]:
        # Never a generated likeness, and never a real person for minors
        # (blueprint 1.3, 9.4). An archive photo of a historical figure in an
        # adult lesson is legitimate (blueprint 6.3): a human decides.
        hard = kind == "generated" or minor
        return GateResult("vision_match", False, hard=hard, score=alignment, detail=detail)
    # Retrieved photos may legitimately contain real text (signs, labels);
    # only generated images are judged on text artefacts.
    soft_flags = flags["misleading_labels"] or flags["anatomy_errors"] or (kind == "generated" and flags["text_artifacts"])
    if soft_flags or alignment < cfg["qa_vision_min_score"]:
        return GateResult("vision_match", False, hard=False, score=alignment, detail=detail)
    return GateResult("vision_match", True, hard=False, score=alignment, detail=detail)


_FACT_SYSTEM = """You check diagrams in an educational app for factual accuracy.
You get the LESSON text and the DIAGRAM data (every label and number the
learner will see). A diagram item is supported when the lesson states it or
it is common, uncontroversial knowledge that the lesson clearly implies.
Reply with JSON only:
{"supported": boolean (true only if every item is supported),
 "unsupported": [short strings naming each unsupported or wrong item]}"""


async def fact_gate(recipe: dict, content: str) -> GateResult:
    from app.services.provider_service import complete_text

    user = f"LESSON:\n{content[:6000]}\n\nDIAGRAM:\n{json.dumps(recipe, ensure_ascii=False)[:4000]}"
    last_error = None
    for _ in (1, 2):
        try:
            raw, in_tok, out_tok, _c = await complete_text("visual_qa", _FACT_SYSTEM, user, max_tokens=300, reasoning_effort="low")
            await governor.record_text_spend("A", "visual_qa", in_tok, out_tok, tier="qa")
            data = _loads_json(raw)
            unsupported = [str(x)[:200] for x in (data.get("unsupported") or [])][:10]
            ok = bool(data.get("supported")) and not unsupported
            return GateResult("fact_check", ok, hard=False, detail={"unsupported": unsupported} if not ok else {})
        except Exception as e:
            last_error = e
            logger.warning("eve qa: fact check attempt failed", exc_info=True)
    return GateResult("fact_check", False, hard=False,
                      detail={"reason": f"fact check failed: {type(last_error).__name__}"})


# ── Review ────────────────────────────────────────────────────────────────────

async def review_candidate(
    *,
    kind: Kind,
    grade_band: str,
    brief: str,
    content: str = "",
    recipe: dict | None = None,
    asset: dict | None = None,
) -> QAResult:
    """Run the gates for one candidate. Never raises."""
    cfg = governor.get_budget_config()
    minor = grade_band in MINOR_BANDS
    gates = [technical_gate(kind, recipe, asset), brand_legal_gate(kind, asset)]
    if decide(gates) == "rejected":
        return QAResult("rejected", gates)

    image_url = (asset or {}).get("url") if kind != "native" else None
    if kind == "native":
        text = recipe_text(recipe)
    else:
        text = " | ".join(x for x in (brief, (asset or {}).get("attribution") or "") if x)
    gates.append(await safety_gate(text, image_url, minor, cfg))
    if decide(gates) == "rejected":
        return QAResult("rejected", gates)

    if kind == "native":
        gates.append(await fact_gate(recipe or {}, content))
    elif image_url:
        audience = "children and teenagers" if minor else "adult learners"
        gates.append(await vision_gate(kind, image_url, brief, audience, cfg, minor=minor))
    return QAResult(decide(gates), gates)


# ── Persistence ───────────────────────────────────────────────────────────────

def record_auto_result(vlo_id: str, result: QAResult) -> None:
    """Store the verdict on the VLO (and its assets) plus one event per gate.
    A rejected VLO is also blocked so reuse never picks it."""
    status = "blocked" if result.verdict == "rejected" else "active"
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE visual_learning_objects SET qa_verdict = %s, qa_checked_at = now(), status = %s, "
                "updated_at = now() WHERE id = %s",
                (result.verdict, status, vlo_id),
            )
            cur.execute(
                "UPDATE visual_assets SET qa_verdict = %s, status = %s WHERE vlo_id = %s",
                (result.verdict, status, vlo_id),
            )
            for g in result.gates:
                cur.execute(
                    """
                    INSERT INTO visual_qa_events (vlo_id, stage, gate, passed, hard, score, verdict, detail, actor)
                    VALUES (%s, 'auto', %s, %s, %s, %s, %s, %s::jsonb, 'auto')
                    """,
                    (vlo_id, g.gate, g.passed, g.hard, g.score, result.verdict, json.dumps(g.detail)),
                )


def _last_auto_verdict(cur, vlo_id: str) -> Optional[str]:
    cur.execute(
        "SELECT verdict FROM visual_qa_events WHERE vlo_id = %s AND stage = 'auto' ORDER BY id DESC LIMIT 1",
        (vlo_id,),
    )
    row = cur.fetchone()
    return row["verdict"] if row else None


def apply_human_decision(vlo_id: str, decision: str, reviewer: str, reason: Optional[str] = None) -> Optional[dict]:
    """Admin approves or rejects. Returns the updated row, or None when the VLO
    does not exist."""
    if decision not in ("approved", "rejected"):
        raise ValueError("decision must be approved or rejected")
    status = "active" if decision == "approved" else "blocked"
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE visual_learning_objects SET qa_verdict = %s, status = %s, qa_reviewed_at = now(), "
                "qa_reviewer = %s, updated_at = now() WHERE id = %s RETURNING id, qa_verdict, status",
                (decision, status, reviewer, vlo_id),
            )
            row = cur.fetchone()
            if not row:
                return None
            cur.execute("UPDATE visual_assets SET qa_verdict = %s, status = %s WHERE vlo_id = %s",
                        (decision, status, vlo_id))
            auto = _last_auto_verdict(cur, vlo_id)
            cur.execute(
                """
                INSERT INTO visual_qa_events (vlo_id, stage, verdict, detail, actor)
                VALUES (%s, 'human', %s, %s::jsonb, %s)
                """,
                (vlo_id, decision, json.dumps({"reason": reason, "auto_verdict": auto}), reviewer),
            )
            return dict(row)


REPORT_REASONS = ("wrong", "confusing", "inappropriate", "broken", "other")


def report_visual(vlo_id: str, uid: str, reason: str, note: Optional[str] = None) -> bool:
    """A learner reports a visual. It is taken down at once (needs_review)
    until an admin decides (blueprint 12.5). An approved visual reported as
    inappropriate is taken down too: one report outweighs one approval for
    child safety. Returns False when the VLO does not exist."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE visual_learning_objects SET qa_verdict = 'needs_review', qa_reviewed_at = NULL, "
                "updated_at = now() WHERE id = %s AND status = 'active' RETURNING id",
                (vlo_id,),
            )
            if not cur.fetchone():
                return False
            cur.execute("UPDATE visual_assets SET qa_verdict = 'needs_review' WHERE vlo_id = %s", (vlo_id,))
            cur.execute(
                "INSERT INTO visual_qa_events (vlo_id, stage, verdict, detail, actor) "
                "VALUES (%s, 'report', 'needs_review', %s::jsonb, %s)",
                (vlo_id, json.dumps({"reason": reason, "note": (note or "")[:500]}), uid),
            )
            return True


def sample_for_review(sample_pct: Optional[float] = None) -> int:
    """Weekly: mark a share of last week's auto-approved VLOs for human review
    (blueprint 12.5). They stay served; the queue shows them as samples."""
    pct = governor.get_budget_config()["qa_sample_pct"] if sample_pct is None else sample_pct
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) AS n FROM visual_learning_objects WHERE qa_verdict = 'auto_approved' "
                "AND qa_checked_at > now() - interval '7 days' AND qa_sampled_at IS NULL"
            )
            n = cur.fetchone()["n"]
            k = math.ceil(n * pct / 100.0) if n and pct > 0 else 0
            if not k:
                return 0
            cur.execute(
                """
                UPDATE visual_learning_objects SET qa_sampled_at = now()
                 WHERE id IN (
                    SELECT id FROM visual_learning_objects
                     WHERE qa_verdict = 'auto_approved' AND qa_checked_at > now() - interval '7 days'
                       AND qa_sampled_at IS NULL
                     ORDER BY random() LIMIT %s)
                RETURNING id
                """,
                (k,),
            )
            ids = [r["id"] for r in cur.fetchall()]
            for vlo_id in ids:
                cur.execute(
                    "INSERT INTO visual_qa_events (vlo_id, stage, verdict, actor) VALUES (%s, 'sample', 'auto_approved', 'scheduler')",
                    (vlo_id,),
                )
            return len(ids)


QUEUE_FILTERS = {
    "needs_review": "v.qa_verdict = 'needs_review'",
    "sample": "v.qa_sampled_at IS NOT NULL AND v.qa_reviewed_at IS NULL AND v.qa_verdict = 'auto_approved'",
    "rejected": "v.qa_verdict = 'rejected'",
}


def review_queue(status: str = "needs_review", limit: int = 50) -> list[dict]:
    where = QUEUE_FILTERS[status]
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT v.id AS vlo_id, v.concept_key, v.grade_band, v.modality, v.renderer_type, v.recipe,
                       v.qa_verdict, v.qa_checked_at, v.qa_sampled_at, v.updated_at,
                       a.external_url AS asset_url, a.attribution, a.license_type, a.source_name,
                       (SELECT json_agg(json_build_object('journey_id', p.journey_id, 'step_id', p.step_id))
                          FROM visual_plans p WHERE p.vlo_id = v.id) AS used_by,
                       (SELECT json_agg(json_build_object('stage', e.stage, 'gate', e.gate, 'passed', e.passed,
                                                          'hard', e.hard, 'score', e.score, 'verdict', e.verdict,
                                                          'detail', e.detail, 'actor', e.actor,
                                                          'created_at', e.created_at) ORDER BY e.id DESC)
                          FROM visual_qa_events e WHERE e.vlo_id = v.id) AS events
                  FROM visual_learning_objects v
                  LEFT JOIN LATERAL (
                      SELECT external_url, attribution, license_type, source_name FROM visual_assets
                       WHERE vlo_id = v.id ORDER BY created_at DESC LIMIT 1) a ON true
                 WHERE {where}
                 ORDER BY v.updated_at ASC
                 LIMIT %s
                """,
                (limit,),
            )
            return [dict(r) for r in cur.fetchall()]


def qa_stats(days: int = 30) -> dict:
    """Verdict counts and how often automated QA agreed with humans
    (blueprint 12.6 needs >= 90% before a content type is promoted)."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT qa_verdict, count(*) AS n FROM visual_learning_objects "
                "WHERE qa_checked_at > now() - make_interval(days => %s) GROUP BY qa_verdict",
                (days,),
            )
            verdicts = {r["qa_verdict"]: r["n"] for r in cur.fetchall()}
            cur.execute(
                """
                SELECT detail->>'auto_verdict' AS auto, verdict AS human, count(*) AS n
                  FROM visual_qa_events
                 WHERE stage = 'human' AND created_at > now() - make_interval(days => %s)
                   AND detail->>'auto_verdict' IS NOT NULL
                 GROUP BY 1, 2
                """,
                (days,),
            )
            pairs = [dict(r) for r in cur.fetchall()]
            cur.execute(
                "SELECT count(*) AS n FROM visual_qa_events WHERE stage = 'report' "
                "AND created_at > now() - make_interval(days => %s)",
                (days,),
            )
            reports = cur.fetchone()["n"]
    # Only confident auto verdicts count; needs_review means QA declined to
    # decide, so it is neither an agreement nor a disagreement.
    confident = [p for p in pairs if p["auto"] in ("auto_approved", "rejected")]
    agree = sum(p["n"] for p in confident
                if (p["auto"] == "auto_approved") == (p["human"] == "approved"))
    decided = sum(p["n"] for p in confident)
    return {
        "days": days,
        "verdicts": verdicts,
        "human_decisions": decided,
        "agreement_pct": round(agree / decided * 100, 1) if decided else None,
        "reports": reports,
    }
