"""EVE Phase 5: atoms (plans/eve-visual-engine).

An atom set is the reusable teaching material for one concept: analogies,
misconceptions with corrections, and a question pool. Keyed
`concept#level#lang#epoch` (blueprint): the epoch is the topic's freshness
epoch, so a changed fact makes a new key and old atoms are never served for
new facts.

Pilot first (README Phase 5): atoms are only generated for topics marked
`atoms_pilot`, and every generation's measured cost is reported next to the
blueprint's estimate (`atoms_est_cents_per_concept`) before generalising.
Generated text passes the QA safety gate (minor profile) before it is saved.
Off while EVE_ATOMS_ENABLED is False.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Optional

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from app.core.config import settings
from app.core.database import get_db

logger = logging.getLogger(__name__)

_LEVEL = re.compile(r"^[a-z_]{2,20}$")
_LANG = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")


class AtomError(ValueError):
    pass


def enabled() -> bool:
    return bool(settings.EVE_ATOMS_ENABLED)


class Analogy(BaseModel):
    text: str = Field(..., min_length=10, max_length=400)
    maps_to: str = Field(..., min_length=3, max_length=200)


class Misconception(BaseModel):
    belief: str = Field(..., min_length=5, max_length=300)
    correction: str = Field(..., min_length=5, max_length=400)


class Question(BaseModel):
    question: str = Field(..., min_length=5, max_length=300)
    options: list[str] = Field(..., min_length=3, max_length=5)
    answer_index: int
    explanation: str = Field(..., min_length=5, max_length=400)

    @field_validator("options")
    @classmethod
    def _options(cls, v: list[str]) -> list[str]:
        v = [o.strip() for o in v]
        if any(not o or len(o) > 160 for o in v):
            raise ValueError("options must be 1-160 characters")
        if len({o.lower() for o in v}) != len(v):
            raise ValueError("options must be different")
        return v

    @model_validator(mode="after")
    def _answer(self):
        if not 0 <= self.answer_index < len(self.options):
            raise ValueError("answer_index must point at an option")
        return self


class AtomSet(BaseModel):
    analogies: list[Analogy] = Field(..., min_length=1, max_length=3)
    misconceptions: list[Misconception] = Field(..., min_length=1, max_length=5)
    questions: list[Question] = Field(..., min_length=3, max_length=8)


def atom_key(concept_key: str, level: str, lang: str, epoch: int) -> str:
    concept = " ".join(concept_key.strip().lower().split())
    return f"{concept}#{level}#{lang}#{epoch}"


def text_of(atoms: AtomSet) -> str:
    parts = []
    for a in atoms.analogies:
        parts += [a.text, a.maps_to]
    for m in atoms.misconceptions:
        parts += [m.belief, m.correction]
    for q in atoms.questions:
        parts += [q.question, *q.options, q.explanation]
    return "\n".join(parts)


SYSTEM = """You write reusable teaching material for one concept in an education app.
Reply with JSON only:
{"analogies": [{"text": "...", "maps_to": "which part of the concept it explains"}],
 "misconceptions": [{"belief": "a common wrong idea", "correction": "why it is wrong and what is right"}],
 "questions": [{"question": "...", "options": ["...", "...", "...", "..."], "answer_index": 0,
                "explanation": "why the answer is right"}]}
Rules: 2-3 analogies, 3-5 misconceptions, 5-8 multiple-choice questions with exactly one right answer.
Pitch it at the LEVEL. Write in the LANGUAGE. Use the CURRENT FACTS for any number or date, never an older one.
Nothing scary, violent or adult; suitable for children."""


def _loads(raw: str) -> dict:
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        raise ValueError("no JSON object")
    return json.loads(m.group(0))


def _topic(cur, topic_key: str) -> Optional[dict]:
    cur.execute("SELECT topic_key, title, enabled, atoms_pilot FROM eve_topics WHERE topic_key = %s", (topic_key,))
    row = cur.fetchone()
    return dict(row) if row else None


def _context(topic_key: str) -> tuple[Optional[dict], int, list[dict]]:
    from app.services.eve_freshness_service import topic_epoch

    with get_db() as conn:
        with conn.cursor() as cur:
            topic = _topic(cur, topic_key)
            if not topic:
                return None, 1, []
            epoch = topic_epoch(cur, topic_key)
            cur.execute("SELECT statement FROM freshness_facts WHERE topic_key = %s ORDER BY fact_key LIMIT 30",
                        (topic_key,))
            return topic, epoch, [dict(r) for r in cur.fetchall()]


def get_cached(key: str) -> Optional[dict]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT atom_key, topic_key, concept_key, level, lang, epoch, payload, model, "
                "cost_cents::float AS cost_cents, created_at FROM concept_atoms WHERE atom_key = %s",
                (key,),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def _save(key: str, topic_key: str, concept_key: str, level: str, lang: str, epoch: int,
          atoms: AtomSet, model: str, cents: float) -> None:
    from app.services.eve_freshness_service import record_run

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO concept_atoms (atom_key, topic_key, concept_key, level, lang, epoch, payload, model, cost_cents)
                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
                ON CONFLICT (atom_key) DO NOTHING
                """,
                (key, topic_key, concept_key, level, lang, epoch, atoms.model_dump_json(), model, cents),
            )
    record_run(topic_key, atoms_generated=1, cost_cents=cents)


async def get_or_generate(topic_key: str, concept_key: str, level: str = "teens", lang: str = "en") -> dict:
    """Cached atoms for the key, or generate them (pilot topics only)."""
    if not enabled():
        raise AtomError("atoms are off (EVE_ATOMS_ENABLED)")
    concept_key = (concept_key or "").strip()
    if not 2 <= len(concept_key) <= 120:
        raise AtomError("concept_key must be 2-120 characters")
    if not _LEVEL.match(level) or not _LANG.match(lang):
        raise AtomError("bad level or lang")
    topic, epoch, facts = await asyncio.to_thread(_context, topic_key)
    if not topic or not topic["enabled"]:
        raise AtomError("unknown topic")
    if not topic["atoms_pilot"]:
        raise AtomError("topic is not an atoms pilot")
    key = atom_key(concept_key, level, lang, epoch)
    cached = await asyncio.to_thread(get_cached, key)
    if cached:
        return {**cached, "cached": True}

    from app.services import eve_cost_governor_service as governor
    from app.services import eve_qa_service
    from app.services.provider_service import complete_text, cost_for_tokens, get_config

    if not await asyncio.to_thread(governor.track_open, "A"):
        raise AtomError("EVE Track A budget is closed")
    model = get_config("eve_atoms")["model"]
    facts_block = "\n".join(f"- {f['statement']}" for f in facts) or "(none)"
    user = (f"TOPIC: {topic['title']}\nCONCEPT: {concept_key}\nLEVEL: {level}\nLANGUAGE: {lang}\n\n"
            f"CURRENT FACTS:\n{facts_block}")
    cents, atoms, error = 0.0, None, None
    for _attempt in range(2):
        prompt = user if error is None else f"{user}\n\nYOUR PREVIOUS ANSWER WAS REJECTED: {error}"
        text, in_tok, out_tok, _ = await complete_text("eve_atoms", SYSTEM, prompt, max_tokens=8000)
        await governor.record_text_spend("A", "eve_atoms", in_tok, out_tok, tier="atoms")
        cents += cost_for_tokens(model, in_tok, out_tok)
        try:
            atoms = AtomSet.model_validate(_loads(text))
            break
        except (ValueError, ValidationError) as e:
            error = str(e)[:400]
    if atoms is None:
        raise AtomError(f"model output failed validation: {error}")

    cfg = await asyncio.to_thread(governor.get_budget_config)
    gate = await eve_qa_service.safety_gate(text_of(atoms), None, True, cfg)
    if not gate.passed:
        raise AtomError(f"atoms failed the safety gate: {gate.detail.get('reason')}")

    await asyncio.to_thread(_save, key, topic_key, concept_key, level, lang, epoch, atoms, model, cents)
    return {"atom_key": key, "topic_key": topic_key, "concept_key": concept_key, "level": level, "lang": lang,
            "epoch": epoch, "payload": atoms.model_dump(), "model": model, "cost_cents": cents, "cached": False}


def list_atoms(topic_key: str) -> list[dict]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT atom_key, concept_key, level, lang, epoch, model, cost_cents::float AS cost_cents, created_at "
                "FROM concept_atoms WHERE topic_key = %s ORDER BY created_at DESC LIMIT 200",
                (topic_key,),
            )
            return [dict(r) for r in cur.fetchall()]


def cost_report(topic_key: str | None = None) -> dict:
    """Measured cost per concept against the blueprint estimate (pilot gate)."""
    from app.services import eve_cost_governor_service as governor

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT topic_key, count(*) AS sets, COALESCE(avg(cost_cents), 0)::float AS avg_cents, "
                "COALESCE(sum(cost_cents), 0)::float AS total_cents FROM concept_atoms "
                "WHERE (%s::text IS NULL OR topic_key = %s) GROUP BY topic_key ORDER BY topic_key",
                (topic_key, topic_key),
            )
            rows = [dict(r) for r in cur.fetchall()]
    est = float(governor.get_budget_config().get("atoms_est_cents_per_concept", 0.5))
    for r in rows:
        r["estimate_cents"] = est
        r["ratio_to_estimate"] = round(r["avg_cents"] / est, 2) if est else None
    return {"estimate_cents_per_concept": est, "topics": rows}
