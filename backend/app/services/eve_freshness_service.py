"""EVE Phase 5: freshness layer (plans/eve-visual-engine, blueprint freshness
docs and fact_deps).

Nightly, for each enabled topic source:

1. Read the source (Wikipedia intro extract or an RSS feed) and hash it.
   Same hash as last time: nothing is written and no model is called.
2. Changed: a model extracts the topic's facts (key, statement, value, terms).
   A fact is only accepted if its value literally appears in the source, so a
   model slip cannot invent a change.
3. A fact whose value changed gets epoch + 1. Only the visuals that depend on
   it (fact_deps) are taken down (status 'deprecated') and their steps
   re-planned with the up-to-date facts. Everything else is left alone.
4. On a day anything changed, the topic's freshness doc for that day is
   written (a snapshot of all its facts).

fact_deps are written when a visual is planned: a fact is linked to a VLO
when the visual shows the fact's value and mentions one of its terms.

Cost per topic per day goes to eve_freshness_runs, written only when a model
was called or something changed. Everything is off while
EVE_FRESHNESS_ENABLED is False.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Optional
from urllib.parse import quote

from pydantic import BaseModel, Field, field_validator

from app.core.config import settings
from app.core.database import get_db

logger = logging.getLogger(__name__)

SOURCE_TEXT_MAX = 12000
FETCH_MAX_BYTES = 1_000_000
MAX_FACTS = 30
USER_AGENT = "ECALT-Freshness/1.0 (educational fact refresh)"
_FACT_KEY = re.compile(r"^[a-z0-9_]{2,60}$")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def enabled() -> bool:
    return bool(settings.EVE_FRESHNESS_ENABLED)


# ── Normalising and matching ──────────────────────────────────────────────────

def normalize(text: str) -> str:
    """Lower case, thousands separators dropped (8,849 -> 8849), single spaces."""
    t = (text or "").lower().replace("−", "-").replace(" ", " ")
    t = re.sub(r"(?<=\d)[, '](?=\d{3}\b)", "", t)
    return " ".join(t.split()).strip(" .")


def _numbers(text: str) -> list[float]:
    return [float(n) for n in _NUMBER.findall(normalize(text))]


def value_in_text(value: str, text: str) -> bool:
    """The value appears in the text: numbers compared as numbers, else a
    whole-word match of the normalised value."""
    v, t = normalize(value), normalize(text)
    if len(v) < 2 and not v.isdigit():
        return False
    nums = _numbers(v)
    if nums:
        have = _numbers(t)
        return all(any(abs(n - h) <= 1e-9 * max(1.0, abs(n)) for h in have) for n in nums)
    return re.search(r"(?<!\w)" + re.escape(v) + r"(?!\w)", t) is not None


def fact_matches(fact: dict, text: str) -> bool:
    """A visual shows a fact when it has the fact's value and one of its terms
    (so "1.7" alone in a recipe does not tie it to every fact worth 1.7)."""
    if not value_in_text(fact["value"], text):
        return False
    terms = [t for t in (fact.get("terms") or []) if t and t.strip()]
    if not terms:
        return False
    t = normalize(text)
    return any(normalize(term) in t for term in terms)


def content_hash(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


# ── Sources ───────────────────────────────────────────────────────────────────

async def _get(url: str, params: dict | None = None) -> Optional[str]:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True,
                                     headers={"User-Agent": USER_AGENT}) as client:
            resp = await client.get(url, params=params)
            if resp.status_code != 200:
                logger.warning("freshness: %s returned %s", url, resp.status_code)
                return None
            if len(resp.content) > FETCH_MAX_BYTES:
                logger.warning("freshness: %s is over %s bytes, skipped", url, FETCH_MAX_BYTES)
                return None
            return resp.text
    except Exception as e:
        logger.warning("freshness: fetch failed for %s: %s", url, type(e).__name__)
        return None


def _strip_html(text: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", text or "").split())


def parse_rss(xml_text: str, limit: int = 20) -> str:
    """Titles and descriptions of the newest items (RSS 2.0 or Atom)."""
    import xml.etree.ElementTree as ET

    if "<!ENTITY" in xml_text or "<!DOCTYPE" in xml_text:
        return ""  # no entity expansion from a remote document
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return ""
    lines = []
    for item in root.iter():
        tag = item.tag.rsplit("}", 1)[-1]
        if tag not in ("item", "entry"):
            continue
        parts = []
        for child in item:
            ctag = child.tag.rsplit("}", 1)[-1]
            if ctag in ("title", "description", "summary"):
                parts.append(_strip_html(child.text or ""))
        if parts:
            lines.append(" - ".join(p for p in parts if p))
        if len(lines) >= limit:
            break
    return "\n".join(lines)


async def fetch_source(kind: str, ref: str) -> Optional[str]:
    if kind == "wikipedia":
        raw = await _get("https://en.wikipedia.org/w/api.php", params={
            "action": "query", "prop": "extracts", "explaintext": "1", "exintro": "1",
            "redirects": "1", "format": "json", "titles": ref,
        })
        if not raw:
            return None
        try:
            pages = json.loads(raw)["query"]["pages"]
            text = next(iter(pages.values())).get("extract") or ""
        except (ValueError, KeyError, StopIteration):
            return None
        return text[:SOURCE_TEXT_MAX] or None
    if kind == "rss":
        if not ref.startswith("https://"):
            return None
        raw = await _get(ref)
        return (parse_rss(raw)[:SOURCE_TEXT_MAX] or None) if raw else None
    return None


def wikipedia_url(ref: str) -> str:
    return "https://en.wikipedia.org/wiki/" + quote(ref.replace(" ", "_"))


# ── Fact extraction ───────────────────────────────────────────────────────────

class FactIn(BaseModel):
    key: str = Field(..., max_length=60)
    statement: str = Field(..., min_length=3, max_length=300)
    value: str = Field(..., min_length=1, max_length=40)
    terms: list[str] = Field(default_factory=list, max_length=6)

    @field_validator("value")
    @classmethod
    def _atomic(cls, v: str) -> str:
        # A short, standalone value (a number with its unit, a date, a name), not a phrase:
        # phrases are copied with a different span on every run and look like changes.
        v = " ".join(v.split())
        if len(v.split()) > 6:
            raise ValueError("value must be a single number, date or name")
        return v

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        v = v.strip().lower()
        if not _FACT_KEY.match(v):
            raise ValueError("fact key must be snake_case")
        return v

    @field_validator("terms")
    @classmethod
    def _terms(cls, v: list[str]) -> list[str]:
        return [t.strip()[:60] for t in v if t and t.strip()]


EXTRACT_SYSTEM = """You keep an education app's facts up to date. From the source text, list the
checkable facts about the topic that a lesson or diagram could show: numbers,
dates, records, counts, names of current holders. Reply with JSON only:
{"facts": [{"key": "snake_case_id", "statement": "one sentence", "value": "the bare value",
            "terms": ["1-3 short names of what the fact is about, e.g. Everest"]}]}
Rules:
- Reuse a key from KNOWN FACTS when it is the same fact, even if the value changed.
- "value" is only the value: a number with its unit ("8,848.86 m"), a date or year ("1953"), or a
  name ("Tenzing Norgay"). Never a phrase or sentence. Copy it exactly as written in the source:
  no converting, rounding or rewording.
- "terms" are words a diagram showing the fact would also contain (the subject's name), not descriptions.
- At most 30 facts. Only facts with such a value. No opinions, nothing that is not in the source."""


def _loads_json(raw: str) -> dict:
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        raise ValueError("no JSON object")
    return json.loads(m.group(0))


def ground_facts(facts: list[FactIn], source_text: str) -> list[FactIn]:
    """Keep only facts whose value is in the source, one per key."""
    seen, kept = set(), []
    for f in facts:
        if f.key in seen or not value_in_text(f.value, source_text):
            continue
        seen.add(f.key)
        kept.append(f)
    return kept[:MAX_FACTS]


async def extract_facts(topic_title: str, source_text: str, known: list[dict]) -> tuple[list[FactIn], float]:
    """Returns (grounded facts, cost in cents). Raises on a model failure."""
    from app.services import eve_cost_governor_service as governor
    from app.services.provider_service import complete_text, cost_for_tokens, get_config

    known_block = "\n".join(f"- {k['fact_key']}: {k['statement']}" for k in known[:MAX_FACTS]) or "(none yet)"
    user = f"TOPIC: {topic_title}\n\nKNOWN FACTS:\n{known_block}\n\nSOURCE TEXT:\n{source_text}"
    text, in_tok, out_tok, _ = await complete_text("eve_freshness", EXTRACT_SYSTEM, user, max_tokens=8000)
    await governor.record_text_spend("A", "eve_freshness", in_tok, out_tok, tier="freshness")
    cents = cost_for_tokens(get_config("eve_freshness")["model"], in_tok, out_tok)
    facts = []
    for item in (_loads_json(text).get("facts") or [])[:MAX_FACTS * 2]:
        try:
            facts.append(FactIn.model_validate(item))
        except Exception:
            continue
    return ground_facts(facts, source_text), cents


# ── Database ──────────────────────────────────────────────────────────────────

@dataclass
class FactChange:
    key: str
    old: str
    new: str
    statement: str


@dataclass
class ApplyResult:
    changed: list[FactChange] = field(default_factory=list)
    added: list[str] = field(default_factory=list)


def known_facts(topic_key: str) -> list[dict]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT fact_key, statement, value, terms, epoch FROM freshness_facts "
                "WHERE topic_key = %s ORDER BY fact_key",
                (topic_key,),
            )
            return [dict(r) for r in cur.fetchall()]


def phrase_in_text(value: str, text: str) -> bool:
    """The whole normalised value appears as a phrase (stricter than
    value_in_text: "72 beats per minute" is not found from a stray 72)."""
    v = normalize(value)
    return bool(v) and re.search(r"(?<![\w.])" + re.escape(v) + r"(?![\w])", normalize(text)) is not None


def apply_facts(topic_key: str, source_id: str, facts: list[FactIn], source_text: str = "") -> ApplyResult:
    """Insert new facts; bump the epoch of facts whose value changed. A fact
    the source no longer mentions is kept (extraction can be partial).

    A value only counts as changed when the old value is gone from this
    source's text and the fact came from this source: a model that copies a
    value with a different span from unchanged text must not take visuals down."""
    result = ApplyResult()
    if not facts:
        return result
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT fact_key, value, source_id::text AS source_id FROM freshness_facts "
                "WHERE topic_key = %s AND fact_key = ANY(%s) FOR UPDATE",
                (topic_key, [f.key for f in facts]),
            )
            rows = cur.fetchall()
            current = {r["fact_key"]: r["value"] for r in rows}
            owner = {r["fact_key"]: r["source_id"] for r in rows}
            for f in facts:
                if f.key not in current:
                    cur.execute(
                        "INSERT INTO freshness_facts (topic_key, fact_key, statement, value, terms, source_id) "
                        "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (topic_key, fact_key) DO NOTHING",
                        (topic_key, f.key, f.statement, f.value, f.terms, source_id),
                    )
                    result.added.append(f.key)
                elif (normalize(current[f.key]) != normalize(f.value)
                      and owner[f.key] in (None, str(source_id))
                      and not phrase_in_text(current[f.key], source_text)):
                    cur.execute(
                        "UPDATE freshness_facts SET statement = %s, value = %s, terms = %s, source_id = %s, "
                        "epoch = epoch + 1, updated_at = now() WHERE topic_key = %s AND fact_key = %s",
                        (f.statement, f.value, f.terms, source_id, topic_key, f.key),
                    )
                    result.changed.append(FactChange(f.key, current[f.key], f.value, f.statement))
    return result


def invalidate_dependants(topic_key: str, fact_keys: list[str]) -> tuple[int, list[tuple[str, str]]]:
    """Take down only the VLOs that show a changed fact and detach them from
    their steps. Returns (VLOs taken down, (journey_id, step_id) to re-plan)."""
    if not fact_keys:
        return 0, []
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE visual_learning_objects SET status = 'deprecated', updated_at = now()
                 WHERE status = 'active'
                   AND id IN (SELECT vlo_id FROM fact_deps WHERE topic_key = %s AND fact_key = ANY(%s))
                RETURNING id
                """,
                (topic_key, fact_keys),
            )
            vlo_ids = [r["id"] for r in cur.fetchall()]
            if not vlo_ids:
                return 0, []
            cur.execute(
                "UPDATE visual_plans SET vlo_id = NULL, execution_status = 'planned', updated_at = now() "
                "WHERE vlo_id = ANY(%s::uuid[]) RETURNING journey_id, step_id",
                ([str(v) for v in vlo_ids],),
            )
            steps = [(r["journey_id"], r["step_id"]) for r in cur.fetchall()]
    return len(vlo_ids), steps


def topic_epoch(cur, topic_key: str) -> int:
    """1 + number of fact changes so far: goes up by one per change."""
    cur.execute("SELECT 1 + COALESCE(SUM(epoch - 1), 0) AS e FROM freshness_facts WHERE topic_key = %s", (topic_key,))
    return int(cur.fetchone()["e"])


def write_doc(topic_key: str, day: date | None = None) -> None:
    day = day or date.today()
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT fact_key, statement, value, epoch FROM freshness_facts WHERE topic_key = %s ORDER BY fact_key",
                (topic_key,),
            )
            facts = [dict(r) for r in cur.fetchall()]
            body = json.dumps(facts, sort_keys=True)
            cur.execute(
                """
                INSERT INTO freshness_docs (topic_key, doc_date, epoch, facts, content_hash)
                VALUES (%s, %s, %s, %s::jsonb, %s)
                ON CONFLICT (topic_key, doc_date) DO UPDATE SET
                    epoch = EXCLUDED.epoch, facts = EXCLUDED.facts, content_hash = EXCLUDED.content_hash
                """,
                (topic_key, day, topic_epoch(cur, topic_key), body, hashlib.sha256(body.encode()).hexdigest()),
            )


def mark_source(source_id: str, new_hash: str) -> None:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE topic_sources SET content_hash = %s, last_changed_at = now() WHERE id = %s",
                (new_hash, source_id),
            )


def record_run(topic_key: str, day: date | None = None, **counts) -> None:
    cols = ("sources_checked", "sources_changed", "facts_changed", "facts_added",
            "vlos_invalidated", "atoms_generated", "cost_cents")
    vals = [counts.get(c, 0) for c in cols]
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO eve_freshness_runs (topic_key, run_date, {', '.join(cols)})
                VALUES (%s, %s, {', '.join(['%s'] * len(cols))})
                ON CONFLICT (topic_key, run_date) DO UPDATE SET
                    {', '.join(f'{c} = eve_freshness_runs.{c} + EXCLUDED.{c}' for c in cols)}
                """,
                [topic_key, day or date.today(), *vals],
            )


# ── fact_deps ─────────────────────────────────────────────────────────────────

_FACTS_TTL = 300.0
# None = never loaded. Not 0.0: time.monotonic() counts from boot, so on a
# machine up for under _FACTS_TTL an "empty at time 0" cache looked fresh.
_facts_cache: Optional[tuple[float, list[dict]]] = None


def clear_cache() -> None:
    global _facts_cache
    _facts_cache = None


def _all_facts() -> list[dict]:
    global _facts_cache
    if _facts_cache is not None and time.monotonic() - _facts_cache[0] < _FACTS_TTL:
        return _facts_cache[1]
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT f.topic_key, f.fact_key, f.value, f.terms FROM freshness_facts f "
                "JOIN eve_topics t ON t.topic_key = f.topic_key WHERE t.enabled"
            )
            facts = [dict(r) for r in cur.fetchall()]
    _facts_cache = (time.monotonic(), facts)
    return facts


def link_vlo(vlo_id: str, texts: list[str]) -> int:
    """Record which tracked facts a visual shows. Never raises."""
    if not enabled() or not vlo_id:
        return 0
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT recipe FROM visual_learning_objects WHERE id = %s", (vlo_id,))
                row = cur.fetchone()
        recipe = (row or {}).get("recipe")
        blob = " \n".join([t for t in texts if t] + ([json.dumps(recipe)] if recipe else []))
        hits = [f for f in _all_facts() if fact_matches(f, blob)]
        if not hits:
            return 0
        with get_db() as conn:
            with conn.cursor() as cur:
                for f in hits:
                    cur.execute(
                        "INSERT INTO fact_deps (topic_key, fact_key, vlo_id) VALUES (%s, %s, %s) "
                        "ON CONFLICT DO NOTHING",
                        (f["topic_key"], f["fact_key"], vlo_id),
                    )
        return len(hits)
    except Exception:
        logger.exception("freshness: link_vlo failed for %s", vlo_id)
        return 0


# ── Re-planning ───────────────────────────────────────────────────────────────

def _step_context(journey_id: str, step_id: str) -> Optional[dict]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT j.steps, j.age_group, j.difficulty, j.uid, s.content FROM journeys j "
                "JOIN step_content s ON s.journey_id = j.id AND s.step_id = %s WHERE j.id = %s",
                (step_id, journey_id),
            )
            row = cur.fetchone()
    if not row:
        return None
    steps = row["steps"] if isinstance(row["steps"], list) else json.loads(row["steps"] or "[]")
    step = next((s for s in steps if str(s.get("id")) == str(step_id)), None)
    if not step:
        return None
    return {
        "step_title": step.get("title") or "",
        "learning_objective": step.get("core_question") or step.get("description") or step.get("title") or "",
        "content": row["content"] or "",
        "age_group": row["age_group"] or "all",
        "difficulty": row["difficulty"] or "beginner",
    }


def facts_note(changes: list[FactChange]) -> str:
    lines = [f"- {c.statement} (was {c.old}, now {c.new})" for c in changes]
    return ("\n\nUP-TO-DATE FACTS (these replace any older figure in the lesson above):\n" + "\n".join(lines)
            if lines else "")


async def replan_steps(steps: list[tuple[str, str]], changes: list[FactChange]) -> int:
    from app.services.visual_orchestrator_service import plan_visual_for_step

    done = 0
    for journey_id, step_id in steps:
        ctx = await asyncio.to_thread(_step_context, journey_id, step_id)
        if not ctx:
            continue
        result = await plan_visual_for_step(
            journey_id=journey_id, step_id=step_id, step_title=ctx["step_title"],
            content=ctx["content"] + facts_note(changes), learning_objective=ctx["learning_objective"],
            age_group=ctx["age_group"], difficulty=ctx["difficulty"],
        )
        done += result.get("status") == "planned"
    return done


# ── Runs ──────────────────────────────────────────────────────────────────────

def _sources(topic_key: str | None, limit: int) -> list[dict]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.topic_key, s.kind, s.ref, s.content_hash, t.title
                  FROM topic_sources s JOIN eve_topics t ON t.topic_key = s.topic_key
                 WHERE s.enabled AND t.enabled AND (%s::text IS NULL OR s.topic_key = %s)
                 ORDER BY s.last_changed_at NULLS FIRST, s.created_at
                 LIMIT %s
                """,
                (topic_key, topic_key, limit),
            )
            return [dict(r) for r in cur.fetchall()]


async def refresh_source(src: dict) -> dict:
    """One source. Unchanged content writes nothing and calls no model."""
    from app.services import eve_cost_governor_service as governor

    out = {"source": str(src["id"]), "topic": src["topic_key"], "status": "unchanged",
           "facts_changed": 0, "facts_added": 0, "vlos_invalidated": 0, "replanned": 0, "cost_cents": 0.0}
    text = await fetch_source(src["kind"], src["ref"])
    if text is None:
        out["status"] = "unreachable"
        return out
    new_hash = content_hash(text)
    if new_hash == src.get("content_hash"):
        return out
    if not await asyncio.to_thread(governor.track_open, "A"):
        out["status"] = "budget_closed"  # hash kept, so it is retried next run
        return out
    known = await asyncio.to_thread(known_facts, src["topic_key"])
    try:
        facts, cents = await extract_facts(src["title"], text, known)
    except Exception as e:
        logger.warning("freshness: extraction failed for %s: %s", src["id"], type(e).__name__)
        out["status"] = "extraction_failed"
        return out
    out["cost_cents"] = cents
    applied = await asyncio.to_thread(apply_facts, src["topic_key"], str(src["id"]), facts, text)
    taken_down, steps = await asyncio.to_thread(
        invalidate_dependants, src["topic_key"], [c.key for c in applied.changed])
    await asyncio.to_thread(mark_source, str(src["id"]), new_hash)
    if applied.changed or applied.added:
        clear_cache()
        await asyncio.to_thread(write_doc, src["topic_key"])
    out.update(status="changed", facts_changed=len(applied.changed), facts_added=len(applied.added),
               vlos_invalidated=taken_down, changes=[c.__dict__ for c in applied.changed])
    if steps:
        out["replanned"] = await replan_steps(steps, applied.changed)
    await asyncio.to_thread(
        record_run, src["topic_key"], sources_checked=1, sources_changed=1,
        facts_changed=len(applied.changed), facts_added=len(applied.added),
        vlos_invalidated=taken_down, cost_cents=cents,
    )
    return out


async def refresh(topic_key: str | None = None) -> dict:
    """Nightly job body (or an admin "run now" for one topic)."""
    if not enabled():
        return {"skipped": "EVE_FRESHNESS_ENABLED is off"}
    from app.services import eve_cost_governor_service as governor

    limit = int(governor.get_budget_config().get("freshness_max_sources_per_run", 50))
    results = []
    for src in await asyncio.to_thread(_sources, topic_key, limit):
        try:
            results.append(await refresh_source(src))
        except Exception:
            logger.exception("freshness: source %s failed", src["id"])
            results.append({"source": str(src["id"]), "topic": src["topic_key"], "status": "error"})
    summary: dict = {"sources": len(results)}
    for key in ("unchanged", "changed", "unreachable", "budget_closed", "extraction_failed", "error"):
        summary[key] = sum(r["status"] == key for r in results)
    summary["vlos_invalidated"] = sum(r.get("vlos_invalidated", 0) for r in results)
    summary["cost_cents"] = round(sum(r.get("cost_cents", 0.0) for r in results), 4)
    summary["results"] = results
    return summary


# ── Admin ─────────────────────────────────────────────────────────────────────

def upsert_topic(topic_key: str, title: str, enabled_: bool = True, atoms_pilot: bool = False) -> None:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO eve_topics (topic_key, title, enabled, atoms_pilot) VALUES (%s, %s, %s, %s)
                ON CONFLICT (topic_key) DO UPDATE SET
                    title = EXCLUDED.title, enabled = EXCLUDED.enabled, atoms_pilot = EXCLUDED.atoms_pilot
                """,
                (topic_key, title, enabled_, atoms_pilot),
            )
    clear_cache()


def add_source(topic_key: str, kind: str, ref: str) -> str:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO topic_sources (topic_key, kind, ref) VALUES (%s, %s, %s)
                ON CONFLICT (topic_key, kind, ref) DO UPDATE SET enabled = true
                RETURNING id
                """,
                (topic_key, kind, ref),
            )
            return str(cur.fetchone()["id"])


def list_topics() -> list[dict]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.topic_key, t.title, t.enabled, t.atoms_pilot,
                       (SELECT count(*) FROM freshness_facts f WHERE f.topic_key = t.topic_key) AS facts,
                       (SELECT count(*) FROM fact_deps d WHERE d.topic_key = t.topic_key) AS dependants,
                       COALESCE((SELECT json_agg(json_build_object(
                            'id', s.id, 'kind', s.kind, 'ref', s.ref, 'enabled', s.enabled,
                            'last_changed_at', s.last_changed_at) ORDER BY s.created_at)
                         FROM topic_sources s WHERE s.topic_key = t.topic_key), '[]'::json) AS sources
                  FROM eve_topics t ORDER BY t.topic_key
                """
            )
            return [dict(r) for r in cur.fetchall()]


def report(days: int = 30) -> dict:
    """Cost and outcome per topic per day."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT topic_key, run_date, sources_checked, sources_changed, facts_changed, facts_added,
                       vlos_invalidated, atoms_generated, cost_cents::float AS cost_cents
                  FROM eve_freshness_runs
                 WHERE run_date >= current_date - %s
                 ORDER BY run_date DESC, topic_key
                """,
                (days,),
            )
            rows = [dict(r) for r in cur.fetchall()]
    by_topic: dict[str, dict] = {}
    for r in rows:
        t = by_topic.setdefault(r["topic_key"], {"days": 0, "cost_cents": 0.0, "vlos_invalidated": 0})
        t["days"] += 1
        t["cost_cents"] += r["cost_cents"]
        t["vlos_invalidated"] += r["vlos_invalidated"]
    for t in by_topic.values():
        t["cost_cents_per_day"] = round(t["cost_cents"] / max(1, days), 4)
        t["cost_cents"] = round(t["cost_cents"], 4)
    return {"days": days, "rows": rows, "by_topic": by_topic}
