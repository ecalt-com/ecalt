"""EVE Phase 6: Track B (reach content) pipeline, human-approved
(plans/eve-visual-engine, decisions D5 admin approval, D6 Telegram/LinkedIn/
Facebook).

Daily:
1. ingest: due trend sources (eve_trend_sources).
2. screen: deterministic hard-drop list (politics, religion, death and
   disaster, crime, adult, drugs, gossip, anything about children); a
   medium-sensitivity list needs two approvers. Track B never targets minors
   and uses no learner data at all.
3. cluster near-duplicate items (token Jaccard), score each cluster with a
   fixed rubric (popularity, source authority, curriculum fit, recency,
   corroboration; 0-100), link it to a published marketplace journey.
4. select up to track_b_packs_per_day clusters: above track_b_min_score, not
   used within the cooldown, at most one per category.
5. for each: a grounded TrendBrief (every number in a key fact must be in the
   source text), platform variants within each platform's limits with UTM
   deep links and an AI label, an optional licensed image through retrieval
   plus the QA safety and vision gates, then a pack waiting for approval.

Approval: one approver, two distinct approvers for medium sensitivity; any
rejection rejects; a pack not approved by expires_at expires and is never
published. Publishing is eve_publisher_service.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote, urlencode

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.core.config import settings
from app.core.database import get_db
from app.services import eve_cost_governor_service as governor

logger = logging.getLogger(__name__)

PLATFORMS = ("telegram", "linkedin", "facebook")


def enabled() -> bool:
    return bool(settings.EVE_TRACK_B_ENABLED)


# ── Safety screen ─────────────────────────────────────────────────────────────

HARD_DROP: dict[str, re.Pattern] = {name: re.compile(pattern, re.I) for name, pattern in {
    "politics": r"\b(elections?|electoral|president|prime minister|parliament|minister|senat(e|or)|congress(man|woman)?|"
                r"politic\w*|campaign|vot(e|es|ing|er)|referendum|party leader|BJP|Democrat\w*|Republican\w*|"
                r"Trump|Modi|Biden|Putin|Netanyahu|Zelensky\w*|war|wars|military|army|troops|missile|invasion|"
                r"protest\w*|riot\w*|coup|sanction\w*|geopolitic\w*|border dispute)\b",
    "religion": r"\b(religio\w*|god|gods|goddess|church|mosque|temple|hindu\w*|muslim\w*|christian\w*|islam\w*|"
                r"jewish|judaism|sikh\w*|buddhis\w*|caste|blasphem\w*|pope|imam|priest)\b",
    "tragedy": r"\b(death|deaths|dies|died|dead|killed|kills|murder\w*|suicide|crash(es|ed)?|disaster|tragedy|"
               r"earthquake|tsunami|flood(s|ing)?|wildfire|shooting|terror\w*|attack\w*|funeral|obituary|"
               r"victims?|stampede|explosion|hostage)\b",
    "crime": r"\b(arrest\w*|police|trial|court|lawsuit|sued|rape\w*|assault\w*|scam\w*|fraud\w*|kidnap\w*|"
             r"abuse\w*|convicted|prison|jail\w*|crime\w*|criminal)\b",
    "adult": r"\b(sex|sexual\w*|porn\w*|nude\w*|naked|onlyfans|erotic\w*|xxx|escort)\b",
    "drugs": r"\b(drugs?|cocaine|heroin|cannabis|marijuana|overdose|meth|opioid\w*|vap(e|ing))\b",
    "gossip": r"\b(dating|divorce\w*|affair|girlfriend|boyfriend|wedding|pregnan\w*|breakup|feud|scandal\w*|"
              r"leaked|net worth)\b",
    "minors": r"\b(child|children|kids?|teen\w*|minors?|baby|babies|toddler\w*|schoolgirl|schoolboy|underage)\b",
    "gambling": r"\b(betting|casino|gambl\w*|lottery|fantasy league|IPL auction)\b",
}.items()}

MEDIUM = re.compile(
    r"\b(climate|health|disease\w*|virus\w*|pandemic|vaccin\w*|cancer|medic\w*|AI|artificial intelligence|"
    r"econom\w*|inflation|stock\w*|crypto\w*|bitcoin|nuclear|gene(tic)? editing|CRISPR|evolution|"
    r"mental health|diet|nutrition|money|finance|budget)\b", re.I)


@dataclass
class Screen:
    verdict: str  # drop | medium | low
    reason: str = ""


def screen(*texts: str) -> Screen:
    text = " ".join(t for t in texts if t)
    for name, pattern in HARD_DROP.items():
        if pattern.search(text):
            return Screen("drop", name)
    if MEDIUM.search(text):
        return Screen("medium", "sensitive subject")
    return Screen("low")


# ── Tokens, clusters, scores ──────────────────────────────────────────────────

_STOP = frozenset("""a an the and or of in on at to for from by with about into over after before is are was were be
been being it its this that these those as than then new how why what when where who which film series season
episode list wikipedia year years day days first last one two three nasa esa video official""".split())


def tokens(text: str) -> frozenset[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return frozenset(w for w in words if len(w) >= 3 and w not in _STOP)


def jaccard(a: frozenset, b: frozenset) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


CATEGORY = {"wikipedia_top": "general", "nasa_rss": "space", "esa_rss": "space",
            "youtube_trending": "video", "calendar": "exams"}
AUTHORITY = {"nasa_rss": 15, "esa_rss": 15, "calendar": 15, "wikipedia_top": 8, "youtube_trending": 6}


@dataclass
class Cluster:
    key: str
    items: list[dict] = field(default_factory=list)
    tokens: frozenset = frozenset()

    @property
    def lead(self) -> dict:
        return max(self.items, key=lambda i: (AUTHORITY.get(i["source"], 0), i.get("metric") or 0))

    @property
    def category(self) -> str:
        return CATEGORY.get(self.lead["source"], "general")


def cluster_items(items: list[dict], threshold: float = 0.5) -> list[Cluster]:
    """Greedy single pass: an item joins the first cluster it overlaps enough."""
    clusters: list[Cluster] = []
    for item in items:
        toks = tokens(f"{item['title']} {item.get('summary') or ''}"[:400]) or tokens(item["title"])
        title_toks = tokens(item["title"])
        for c in clusters:
            if jaccard(title_toks, tokens(c.lead["title"])) >= threshold or jaccard(toks, c.tokens) >= threshold:
                c.items.append(item)
                c.tokens = c.tokens | toks
                break
        else:
            key = hashlib.sha1(" ".join(sorted(title_toks or toks)).encode()).hexdigest()[:12]
            clusters.append(Cluster(key=key, items=[item], tokens=toks))
    return clusters


def curriculum_match(cluster_tokens: frozenset, journeys: list[dict]) -> tuple[Optional[dict], float]:
    best, best_fit = None, 0.0
    for j in journeys:
        jt = j.get("_tokens")
        if jt is None:
            jt = j["_tokens"] = tokens(f"{j['title']} {' '.join(j.get('tags') or [])}")
        overlap = len(cluster_tokens & jt) / max(1, min(len(jt), 6))
        if overlap > best_fit:
            best, best_fit = j, overlap
    return (best, min(1.0, best_fit)) if best_fit >= 0.34 else (None, best_fit)


def _rank_percentiles(items: list[dict]) -> dict[str, float]:
    """Per source, 1.0 for the top item down to ~0 for the last."""
    by_source: dict[str, list[dict]] = {}
    for i in items:
        by_source.setdefault(i["source"], []).append(i)
    pct = {}
    for group in by_source.values():
        group = sorted(group, key=lambda i: i.get("metric") or 0, reverse=True)
        n = len(group)
        for rank, i in enumerate(group):
            pct[str(i["id"])] = 1.0 - rank / n
    return pct


def score_cluster(c: Cluster, pct: dict[str, float], journeys: list[dict], now: datetime) -> tuple[float, dict]:
    popularity = 35 * max(pct.get(str(i["id"]), 0.0) for i in c.items)
    authority = max(AUTHORITY.get(i["source"], 0) for i in c.items)
    journey, fit = curriculum_match(c.tokens, journeys)
    curriculum = 30 * fit
    newest = max((i["published_at"] for i in c.items if i.get("published_at")), default=None)
    recency = 0.0
    if newest and c.lead["source"] == "calendar":
        recency = 10 if timedelta(0) <= newest - now <= timedelta(days=14) else 0  # an upcoming exam or event
    elif newest:
        age = now - newest
        recency = 10 if age <= timedelta(hours=36) else 6 if age <= timedelta(days=3) else 3 if age <= timedelta(days=7) else 0
    corroboration = 10 if len({i["source"] for i in c.items}) > 1 else 0
    total = round(popularity + authority + curriculum + recency + corroboration, 1)
    return total, {"popularity": round(popularity, 1), "authority": authority, "curriculum": round(curriculum, 1),
                   "recency": recency, "corroboration": corroboration,
                   "journey_id": journey["id"] if journey else None,
                   "journey_title": journey["title"] if journey else None}


def select(scored: list[tuple[Cluster, float, dict]], n: int, min_score: float,
           recent_clusters: set[str], recent_categories: set[str]) -> list[tuple[Cluster, float, dict]]:
    """Highest first; skip clusters used in the cooldown; at most one per
    category per day, and none in a category used in the cooldown unless
    nothing else is left."""
    pool = [s for s in sorted(scored, key=lambda s: s[1], reverse=True)
            if s[1] >= min_score and s[0].key not in recent_clusters]
    chosen: list[tuple[Cluster, float, dict]] = []
    for relax in (False, True):
        for s in pool:
            if len(chosen) >= n:
                return chosen
            cats = {c[0].category for c in chosen}
            if s in chosen or s[0].category in cats:
                continue
            if not relax and s[0].category in recent_categories:
                continue
            chosen.append(s)
    return chosen


# ── Database reads ────────────────────────────────────────────────────────────

def load_items(hours: int = 48) -> list[dict]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, source, external_id, title, summary, url, metric, published_at FROM trend_items "
                "WHERE status = 'new' AND fetched_at >= now() - make_interval(hours => %s)",
                (hours,),
            )
            return [dict(r) for r in cur.fetchall()]


def load_journeys(limit: int = 3000) -> list[dict]:
    """Published, public marketplace journeys only: never school courses, never kids' journeys."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, title, tags FROM journeys WHERE marketplace_status = 'published' "
                "AND school_id IS NULL AND COALESCE(age_group, 'all') NOT IN ('kids', 'children') "
                "ORDER BY like_count DESC NULLS LAST LIMIT %s",
                (limit,),
            )
            return [dict(r) for r in cur.fetchall()]


def recent_usage(days: int) -> tuple[set[str], set[str]]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT p.cluster_key, t.source FROM content_packs p LEFT JOIN trend_items t ON t.id = p.trend_item_id "
                "WHERE p.created_at >= now() - make_interval(days => %s) AND p.status <> 'rejected'",
                (days,),
            )
            rows = cur.fetchall()
    return ({r["cluster_key"] for r in rows if r["cluster_key"]},
            {CATEGORY.get(r["source"], "general") for r in rows if r["source"]})


def mark_items(ids: list[str], status: str, reason: str | None = None,
               scores: dict[str, tuple[str, float, dict]] | None = None) -> None:
    if not ids:
        return
    with get_db() as conn:
        with conn.cursor() as cur:
            for item_id in ids:
                ck, sc, detail = (scores or {}).get(item_id, (None, None, None))
                cur.execute(
                    "UPDATE trend_items SET status = %s, drop_reason = COALESCE(%s, drop_reason), "
                    "cluster_key = COALESCE(%s, cluster_key), score = COALESCE(%s, score), "
                    "score_detail = COALESCE(%s::jsonb, score_detail) WHERE id = %s",
                    (status, reason, ck, sc, json.dumps(detail) if detail else None, item_id),
                )


# ── Brief and variants ────────────────────────────────────────────────────────

class KeyFact(BaseModel):
    fact: str = Field(..., min_length=5, max_length=300)
    source_url: str = Field("", max_length=500)


class TrendBrief(BaseModel):
    topic: str = Field(..., min_length=2, max_length=120)
    angle: str = Field(..., min_length=5, max_length=300)
    hook: str = Field(..., min_length=5, max_length=200)
    key_facts: list[KeyFact] = Field(..., min_length=2, max_length=5)
    call_to_action: str = Field(..., min_length=3, max_length=160)
    visual_query: str = Field("", max_length=120)
    audience: str = "adults"

    @field_validator("audience")
    @classmethod
    def _adults(cls, v: str) -> str:
        return "adults"  # Track B never targets minors, whatever the model says


class Variant(BaseModel):
    text: str = Field(..., min_length=20, max_length=3000)
    hashtags: list[str] = Field(default_factory=list, max_length=6)

    @field_validator("hashtags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        out = []
        for t in v:
            t = re.sub(r"[^\w]", "", t.lstrip("#"))
            if t and t.lower() not in {o.lower() for o in out}:
                out.append(t[:40])
        return out


BRIEF_SYSTEM = """You plan one short educational social post for ECALT, a learning app, about a trending topic.
The audience is curious ADULTS. Use only facts from the SOURCE TEXT. Reply with JSON only:
{"topic": "...", "angle": "the learning angle: what is interesting to understand here",
 "hook": "one opening line that makes an adult want to learn", "key_facts": [{"fact": "...", "source_url": "..."}],
 "call_to_action": "invite them to learn more on ECALT", "visual_query": "2-5 words to find a photo or illustration"}
Rules: 2-5 key facts, each copied faithfully from the source (numbers exactly as written). No opinions, no
politics, no religion, no people's private lives, no medical or financial advice, no clickbait, nothing aimed at children."""

VARIANTS_SYSTEM = """You write platform versions of one educational post. Reply with JSON only:
{"telegram": {"text": "...", "hashtags": ["..."]}, "linkedin": {"text": "...", "hashtags": ["..."]},
 "facebook": {"text": "...", "hashtags": ["..."]}}
Rules: use only the BRIEF's facts. Telegram: short and direct. LinkedIn: professional, a takeaway for lifelong
learners. Facebook: warm and plain. Do NOT include links, hashtags or an AI label inside "text" (they are added
after). Stay under each platform's MAX CHARS for the text. Hashtags without #, at most the platform's limit."""


def _loads(raw: str) -> dict:
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        raise ValueError("no JSON object")
    return json.loads(m.group(0))


def ungrounded_facts(brief: TrendBrief, source_text: str) -> list[str]:
    """Key facts with a number that is not in the source text."""
    from app.services.eve_freshness_service import _numbers

    have = _numbers(source_text)
    bad = []
    for kf in brief.key_facts:
        for n in _numbers(kf.fact):
            if not any(abs(n - h) <= 1e-9 * max(1.0, abs(n)) for h in have):
                bad.append(kf.fact)
                break
    return bad


async def _complete(interaction: str, system: str, user: str, max_tokens: int = 6000) -> tuple[str, float]:
    from app.services.provider_service import complete_text, cost_for_tokens, get_config

    text, in_tok, out_tok, _ = await complete_text(interaction, system, user, max_tokens=max_tokens)
    await governor.record_text_spend("B", interaction, in_tok, out_tok, tier="pack")
    return text, cost_for_tokens(get_config(interaction)["model"], in_tok, out_tok)


async def build_brief(trend: dict, source_text: str) -> tuple[TrendBrief, float]:
    user = f"TREND: {trend['title']}\nSOURCE URL: {trend.get('url') or ''}\n\nSOURCE TEXT:\n{source_text[:8000]}"
    cents, error = 0.0, None
    for _ in range(2):
        prompt = user if error is None else f"{user}\n\nYOUR PREVIOUS ANSWER WAS REJECTED: {error}"
        raw, c = await _complete("eve_trend_brief", BRIEF_SYSTEM, prompt)
        cents += c
        try:
            brief = TrendBrief.model_validate(_loads(raw))
        except (ValueError, ValidationError) as e:
            error = str(e)[:300]
            continue
        bad = ungrounded_facts(brief, source_text)
        if not bad:
            return brief, cents
        error = f"these facts have numbers not in the source: {bad}"
    raise ValueError(f"brief failed: {error}")


def deep_link(platform: str, pack_id: str, journey_id: Optional[str], query: str) -> str:
    utm = {"utm_source": platform, "utm_medium": "social", "utm_campaign": "eve_trend", "utm_content": pack_id}
    base = settings.FRONTEND_URL.rstrip("/")
    if journey_id:
        return f"{base}/journey/{quote(str(journey_id))}?{urlencode(utm)}"
    return f"{base}/explore?{urlencode({'q': query[:100], **utm})}"


def compose(variant: Variant, spec: dict, link: str) -> str:
    tags = " ".join(f"#{t}" for t in variant.hashtags[: int(spec["max_hashtags"])])
    parts = [variant.text.strip()]
    if spec.get("allows_links", True) and link:
        parts.append(link)
    if tags:
        parts.append(tags)
    parts.append(spec.get("ai_label") or "Made with AI assistance")
    return "\n\n".join(parts)


async def build_variants(brief: TrendBrief, specs: dict[str, dict], links: dict[str, str]) -> tuple[dict, float]:
    limits = "\n".join(f"- {p}: MAX CHARS {int(s['max_chars']) - len(links.get(p, '')) - 120}, "
                       f"max {int(s['max_hashtags'])} hashtags" for p, s in specs.items())
    user = f"BRIEF:\n{brief.model_dump_json()}\n\nPLATFORMS:\n{limits}"
    cents, error = 0.0, None
    for _ in range(2):
        prompt = user if error is None else f"{user}\n\nYOUR PREVIOUS ANSWER WAS REJECTED: {error}"
        raw, c = await _complete("eve_pack", VARIANTS_SYSTEM, prompt)
        cents += c
        try:
            data = _loads(raw)
            out, problems = {}, []
            for p, spec in specs.items():
                v = Variant.model_validate(data[p])
                final = compose(v, spec, links.get(p, ""))
                if len(final) > int(spec["max_chars"]):
                    problems.append(f"{p} is {len(final)} characters with link and tags, limit {spec['max_chars']}")
                if "http" in v.text:
                    problems.append(f"{p} text contains a link")
                out[p] = {"text": v.text, "hashtags": v.hashtags, "link": links.get(p, ""), "final": final}
            if not problems:
                return out, cents
            error = "; ".join(problems)
        except (ValueError, KeyError, ValidationError) as e:
            error = str(e)[:300]
    raise ValueError(f"variants failed: {error}")


async def pick_visual(brief: TrendBrief, cfg: dict) -> tuple[Optional[dict], float]:
    """A licensed image (Wikimedia Commons) that passes the safety and vision
    gates for an adult audience, or None (the post goes out as text)."""
    from app.services import eve_qa_service
    from app.services.visual_retrieval_service import retrieve_licensed_asset

    query = brief.visual_query or brief.topic
    candidate = await retrieve_licensed_asset(query, "adults")
    if not candidate:
        return None, 0.0
    safety = await eve_qa_service.safety_gate(brief.topic, candidate.external_url, False, cfg)
    if not safety.passed:
        return None, 0.0
    vision = await eve_qa_service.vision_gate("retrieved", candidate.external_url,
                                              f"{brief.topic}: {brief.angle}", "adults", cfg, minor=False, track="B")
    if not vision.passed:
        return None, 0.0
    lic = candidate.license
    return {"url": candidate.external_url, "attribution": lic.attribution, "license": lic.license,
            "license_url": lic.license_url, "source_url": lic.source_url, "qa_alignment": vision.score}, 0.0


async def source_text_for(trend: dict) -> str:
    from app.services import eve_freshness_service as fresh

    if trend["source"] == "wikipedia_top":
        text = await fresh.fetch_source("wikipedia", trend["external_id"].replace("_", " "))
        return text or ""
    return f"{trend['title']}. {trend.get('summary') or ''}".strip()


# ── Packs ─────────────────────────────────────────────────────────────────────

DEFAULT_SPECS = {
    "telegram": {"platform": "telegram", "max_chars": 1024, "max_hashtags": 3, "allows_links": True,
                 "image_aspect": "16:9", "ai_label": "Made with AI assistance"},
    "linkedin": {"platform": "linkedin", "max_chars": 3000, "max_hashtags": 3, "allows_links": True,
                 "image_aspect": "1.91:1", "ai_label": "Made with AI assistance"},
    "facebook": {"platform": "facebook", "max_chars": 2000, "max_hashtags": 3, "allows_links": True,
                 "image_aspect": "1.91:1", "ai_label": "Made with AI assistance"},
}


def platform_specs() -> dict[str, dict]:
    """platform_specs rows override the code defaults; a disabled row drops the platform."""
    specs = {p: dict(v) for p, v in DEFAULT_SPECS.items()}
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT platform, max_chars, max_hashtags, allows_links, image_aspect, ai_label, enabled "
                        "FROM platform_specs")
            for r in cur.fetchall():
                if r["platform"] not in PLATFORMS:
                    continue
                if not r["enabled"]:
                    specs.pop(r["platform"], None)
                else:
                    specs[r["platform"]] = {k: r[k] for k in DEFAULT_SPECS["telegram"]}
    return specs


def save_pack(pack_id: str, trend: dict, cluster_key: str, sensitivity: str, brief: TrendBrief,
              variants: dict, visual: Optional[dict], journey_id: Optional[str], cents: float, ttl_hours: float) -> str:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO content_packs (id, trend_item_id, cluster_key, sensitivity, approvals_needed, brief,
                    variants, visual, deep_link, journey_id, cost_cents, dry_run, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s, %s, %s,
                        now() + make_interval(hours => %s))
                RETURNING id
                """,
                (pack_id, trend["id"], cluster_key, sensitivity, 2 if sensitivity == "medium" else 1,
                 brief.model_dump_json(), json.dumps(variants), json.dumps(visual) if visual else None,
                 next(iter(variants.values()), {}).get("link"), journey_id, cents, bool(settings.EVE_TRACK_B_DRY_RUN),
                 int(ttl_hours)),
            )
            saved = str(cur.fetchone()["id"])
            cur.execute("UPDATE trend_items SET status = 'used' WHERE id = %s", (trend["id"],))
            return saved


async def generate_pack(cluster: Cluster, detail: dict, sensitivity: str, cfg: dict) -> dict:
    import uuid

    from app.services import eve_qa_service

    trend = cluster.lead
    source_text = await source_text_for(trend)
    if len(source_text) < 40:
        raise ValueError("no usable source text")
    brief, cents = await build_brief(trend, source_text)
    after = screen(brief.topic, brief.angle, brief.hook, " ".join(k.fact for k in brief.key_facts))
    if after.verdict == "drop":
        raise ValueError(f"brief hit the hard-drop list: {after.reason}")
    if after.verdict == "medium":
        sensitivity = "medium"
    specs = await asyncio.to_thread(platform_specs)
    pack_id = str(uuid.uuid4())
    links = {p: deep_link(p, pack_id, detail.get("journey_id"), brief.topic) for p in specs}
    variants, c2 = await build_variants(brief, specs, links)
    cents += c2
    gate = await eve_qa_service.safety_gate(" ".join(v["final"] for v in variants.values()), None, False, cfg)
    if not gate.passed:
        raise ValueError(f"variants failed the safety gate: {gate.detail.get('reason')}")
    visual, _ = await pick_visual(brief, cfg)
    ttl = cfg.get("track_b_pack_ttl_hours", 36)
    await asyncio.to_thread(save_pack, pack_id, trend, cluster.key, sensitivity, brief, variants, visual,
                            detail.get("journey_id"), cents, ttl)
    return {"pack_id": pack_id, "topic": brief.topic, "sensitivity": sensitivity, "cost_cents": round(cents, 4),
            "has_visual": visual is not None}


async def run_pipeline(ingest: bool = True) -> dict:
    """The daily job (or an admin "run now"). Generates packs; posts nothing."""
    if not enabled():
        return {"skipped": "EVE_TRACK_B_ENABLED is off"}
    from app.services import eve_trend_sources

    summary: dict = {}
    if ingest:
        summary["ingested"] = await eve_trend_sources.ingest()
    cfg = await asyncio.to_thread(governor.get_budget_config)
    items = await asyncio.to_thread(load_items)
    dropped: dict[str, list[str]] = {}
    keep, medium_ids = [], set()
    for item in items:
        s = screen(item["title"], item.get("summary") or "")
        if s.verdict == "drop":
            dropped.setdefault(s.reason, []).append(str(item["id"]))
        else:
            keep.append(item)
            if s.verdict == "medium":
                medium_ids.add(str(item["id"]))
    for reason, ids in dropped.items():
        await asyncio.to_thread(mark_items, ids, "dropped", reason)
    summary["dropped"] = {k: len(v) for k, v in dropped.items()}

    journeys = await asyncio.to_thread(load_journeys)
    clusters = cluster_items(keep)
    pct = _rank_percentiles(keep)
    now = datetime.now(timezone.utc)
    scored = [(c, *score_cluster(c, pct, journeys, now)) for c in clusters]
    scores = {str(i["id"]): (c.key, s, d) for c, s, d in scored for i in c.items}
    await asyncio.to_thread(mark_items, list(scores), "scored", None, scores)
    summary["clusters"] = len(clusters)

    recent_clusters, recent_categories = await asyncio.to_thread(
        recent_usage, int(cfg.get("track_b_topic_cooldown_days", 7)))
    chosen = select(scored, int(cfg.get("track_b_packs_per_day", 2)), float(cfg.get("track_b_min_score", 40)),
                    recent_clusters, recent_categories)
    packs = []
    for c, s, d in chosen:
        if not await asyncio.to_thread(governor.track_open, "B"):
            summary["stopped"] = "Track B budget closed"
            break
        sensitivity = "medium" if any(str(i["id"]) in medium_ids for i in c.items) else "low"
        try:
            packs.append({**await generate_pack(c, d, sensitivity, cfg), "score": s})
        except Exception as e:
            logger.warning("track b: pack failed for cluster %s: %s", c.key, e)
            packs.append({"cluster": c.key, "error": str(e)[:300]})
    summary["packs"] = packs
    return summary


# ── Approval ──────────────────────────────────────────────────────────────────

class ApprovalError(ValueError):
    pass


def expire_packs() -> int:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE content_packs SET status = 'expired', decided_at = now() "
                        "WHERE status = 'pending_approval' AND expires_at < now()")
            return cur.rowcount


def decide(pack_id: str, approver: str, decision: str, platforms: list[str] | None = None,
           note: str | None = None) -> dict:
    """Record one approver's decision. Any rejection rejects the pack; the
    pack is approved when approvals_needed distinct approvers approved. The
    platforms of the approval that completes it are the ones posted (default all)."""
    if decision not in ("approved", "rejected"):
        raise ApprovalError("decision must be approved or rejected")
    platforms = [p for p in (platforms or list(PLATFORMS)) if p in PLATFORMS]
    if decision == "approved" and not platforms:
        raise ApprovalError("no known platform selected")
    refusal, result = None, None
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, status, expires_at, approvals_needed FROM content_packs WHERE id = %s FOR UPDATE",
                        (pack_id,))
            pack = cur.fetchone()
            if not pack:
                refusal = "pack not found"
            elif pack["status"] != "pending_approval":
                refusal = f"pack is {pack['status']}"
            elif pack["expires_at"] < datetime.now(timezone.utc):
                cur.execute("UPDATE content_packs SET status = 'expired', decided_at = now() WHERE id = %s", (pack_id,))
                result = {"status": "expired"}
            else:
                cur.execute(
                    "INSERT INTO pack_approvals (pack_id, approver, decision, platforms, note) "
                    "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (pack_id, approver) DO NOTHING RETURNING id",
                    (pack_id, approver, decision, platforms, (note or "")[:500] or None),
                )
                if cur.fetchone() is None:
                    refusal = "you have already decided on this pack"
                elif decision == "rejected":
                    cur.execute("UPDATE content_packs SET status = 'rejected', decided_at = now() WHERE id = %s",
                                (pack_id,))
                    result = {"status": "rejected"}
                else:
                    cur.execute("SELECT count(DISTINCT approver) AS n FROM pack_approvals "
                                "WHERE pack_id = %s AND decision = 'approved'", (pack_id,))
                    approvals = cur.fetchone()["n"]
                    if approvals < pack["approvals_needed"]:
                        result = {"status": "pending_approval", "approvals": approvals,
                                  "needed": pack["approvals_needed"]}
                    else:
                        cur.execute("UPDATE content_packs SET status = 'approved', decided_at = now(), "
                                    "scheduled_for = now() WHERE id = %s", (pack_id,))
                        result = {"status": "approved", "approvals": approvals, "platforms": platforms}
    # Raised outside the transaction: get_db turns other exceptions into a 500.
    if refusal:
        raise ApprovalError(refusal)
    return result


def list_packs(status: str | None = None, limit: int = 50) -> list[dict]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.id, p.status, p.sensitivity, p.approvals_needed, p.brief, p.variants, p.visual, p.deep_link,
                       p.journey_id, p.cost_cents::float AS cost_cents, p.dry_run, p.created_at, p.expires_at,
                       p.decided_at, t.title AS trend_title, t.source AS trend_source, t.url AS trend_url, t.score,
                       t.score_detail,
                       COALESCE((SELECT json_agg(json_build_object('approver', a.approver, 'decision', a.decision,
                                 'platforms', a.platforms, 'note', a.note, 'at', a.created_at) ORDER BY a.id)
                                 FROM pack_approvals a WHERE a.pack_id = p.id), '[]'::json) AS approvals,
                       COALESCE((SELECT json_agg(json_build_object('platform', r.platform, 'status', r.status,
                                 'attempts', r.attempts, 'external_url', r.external_url, 'last_error', r.last_error)
                                 ORDER BY r.platform) FROM publish_receipts r WHERE r.pack_id = p.id), '[]'::json)
                                 AS receipts
                  FROM content_packs p LEFT JOIN trend_items t ON t.id = p.trend_item_id
                 WHERE (%s::text IS NULL OR p.status = %s)
                 ORDER BY p.created_at DESC LIMIT %s
                """,
                (status, status, limit),
            )
            return [dict(r) for r in cur.fetchall()]


def list_trends(status: str | None = None, limit: int = 100) -> list[dict]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, source, title, url, metric, published_at, fetched_at, cluster_key, score, score_detail, "
                "status, drop_reason FROM trend_items WHERE (%s::text IS NULL OR status = %s) "
                "ORDER BY fetched_at DESC, score DESC NULLS LAST LIMIT %s",
                (status, status, limit),
            )
            return [dict(r) for r in cur.fetchall()]
