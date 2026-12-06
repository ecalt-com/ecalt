"""EVE Phase 6: Track B trend source adapters (plans/eve-visual-engine).

Official APIs and feeds only, no scraping (Reddit and X stay out until their
terms are reviewed):
- wikipedia_top: Wikimedia pageviews "top" API, yesterday's most-read pages.
- nasa_rss, esa_rss: agency news feeds.
- youtube_trending: YouTube Data API mostPopular in the Education category
  (only when YOUTUBE_API_KEY is set; one quota unit per call).
- calendar: exam and event dates entered by an admin (no fetching).

Each source has a minimum interval between fetches, checked against the last
fetched_at in trend_items, so a restart or a manual run cannot hammer it.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Optional
from urllib.parse import quote

from app.core.config import settings
from app.core.database import get_db

logger = logging.getLogger(__name__)

USER_AGENT = "ECALT-Trends/1.0 (educational content research)"
FETCH_MAX_BYTES = 2_000_000

FEEDS = {
    "nasa_rss": "https://www.nasa.gov/news-release/feed/",
    "esa_rss": "https://www.esa.int/rssfeed/Our_Activities/Space_Science",
}
MIN_INTERVAL_HOURS = {"wikipedia_top": 20, "nasa_rss": 6, "esa_rss": 6, "youtube_trending": 20}
SOURCES = tuple(MIN_INTERVAL_HOURS)

# Pages that are always popular and never a trend.
_WIKI_SKIP = re.compile(
    r"^(Main_Page|Special:|Wikipedia:|Portal:|File:|Help:|Talk:|Category:|Template:|User:|Deaths_in_|-$|"
    r"Cleopatra|XXX|Pornhub|OnlyFans|xHamster|XVideos)", re.I)


@dataclass
class TrendIn:
    source: str
    external_id: str
    title: str
    summary: str = ""
    url: str = ""
    metric: float = 0.0
    published_at: Optional[datetime] = None


async def _get(url: str, params: dict | None = None) -> Optional[str]:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True,
                                     headers={"User-Agent": USER_AGENT}) as client:
            resp = await client.get(url, params=params)
            if resp.status_code != 200 or len(resp.content) > FETCH_MAX_BYTES:
                logger.warning("trends: %s returned %s (%s bytes)", url, resp.status_code, len(resp.content))
                return None
            return resp.text
    except Exception as e:
        logger.warning("trends: fetch failed for %s: %s", url, type(e).__name__)
        return None


def _strip_html(text: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", text or "").split())


def parse_feed_items(xml_text: str, source: str, limit: int = 30) -> list[TrendIn]:
    """RSS 2.0 or Atom items. Refuses documents with a DTD (no entity expansion)."""
    import xml.etree.ElementTree as ET

    if not xml_text or "<!ENTITY" in xml_text or "<!DOCTYPE" in xml_text:
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    items = []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
            continue
        fields: dict[str, str] = {}
        for child in node:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "link" and child.get("href"):
                fields.setdefault("link", child.get("href"))
            elif child.text:
                fields.setdefault(tag, child.text.strip())
        title = _strip_html(fields.get("title", ""))
        if not title:
            continue
        link = fields.get("link", "")
        published = None
        for key in ("pubDate", "published", "updated"):
            if fields.get(key):
                try:
                    published = parsedate_to_datetime(fields[key])
                except (TypeError, ValueError):
                    try:
                        published = datetime.fromisoformat(fields[key].replace("Z", "+00:00"))
                    except ValueError:
                        published = None
                break
        items.append(TrendIn(
            source=source, external_id=(fields.get("guid") or fields.get("id") or link or title)[:300],
            title=title[:300], summary=_strip_html(fields.get("description") or fields.get("summary") or "")[:1000],
            url=link[:500], metric=float(limit - len(items)), published_at=published,
        ))
        if len(items) >= limit:
            break
    return items


async def fetch_wikipedia_top(day: date | None = None, limit: int = 50) -> list[TrendIn]:
    import json

    day = day or (datetime.now(timezone.utc).date() - timedelta(days=1))
    url = (f"https://wikimedia.org/api/rest_v1/metrics/pageviews/top/en.wikipedia/all-access/"
           f"{day:%Y}/{day:%m}/{day:%d}")
    raw = await _get(url)
    if not raw:
        return []
    try:
        articles = json.loads(raw)["items"][0]["articles"]
    except (ValueError, KeyError, IndexError):
        return []
    out = []
    for a in articles:
        name = a.get("article", "")
        if not name or _WIKI_SKIP.match(name):
            continue
        out.append(TrendIn(
            source="wikipedia_top", external_id=name[:300], title=name.replace("_", " ")[:300],
            url="https://en.wikipedia.org/wiki/" + quote(name), metric=float(a.get("views") or 0),
            published_at=datetime(day.year, day.month, day.day, tzinfo=timezone.utc),
        ))
        if len(out) >= limit:
            break
    return out


async def fetch_feed(source: str) -> list[TrendIn]:
    raw = await _get(FEEDS[source])
    return parse_feed_items(raw or "", source)


async def fetch_youtube_trending(limit: int = 25) -> list[TrendIn]:
    import json

    key = getattr(settings, "YOUTUBE_API_KEY", "") or ""
    if not key:
        return []
    raw = await _get("https://www.googleapis.com/youtube/v3/videos", params={
        "part": "snippet,statistics", "chart": "mostPopular", "videoCategoryId": "27",
        "regionCode": getattr(settings, "EVE_TRACK_B_REGION", "IN") or "IN", "maxResults": str(limit), "key": key,
    })
    if not raw:
        return []
    out = []
    try:
        for v in json.loads(raw).get("items", []):
            sn = v.get("snippet") or {}
            published = None
            if sn.get("publishedAt"):
                published = datetime.fromisoformat(sn["publishedAt"].replace("Z", "+00:00"))
            out.append(TrendIn(
                source="youtube_trending", external_id=str(v["id"])[:300], title=(sn.get("title") or "")[:300],
                summary=(sn.get("description") or "")[:1000], url=f"https://www.youtube.com/watch?v={v['id']}",
                metric=float((v.get("statistics") or {}).get("viewCount") or 0), published_at=published,
            ))
    except (ValueError, KeyError, TypeError):
        return []
    return [t for t in out if t.title]


def last_fetched(source: str) -> Optional[datetime]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT max(fetched_at) AS at FROM trend_items WHERE source = %s", (source,))
            row = cur.fetchone()
            return row["at"] if row else None


def due(source: str, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    at = last_fetched(source)
    return at is None or now - at >= timedelta(hours=MIN_INTERVAL_HOURS[source])


async def fetch(source: str) -> list[TrendIn]:
    if source == "wikipedia_top":
        return await fetch_wikipedia_top()
    if source in FEEDS:
        return await fetch_feed(source)
    if source == "youtube_trending":
        return await fetch_youtube_trending()
    return []


def store(items: list[TrendIn]) -> int:
    """Upsert: a repeat of a known item refreshes its metric and fetch time,
    keeping its status (a used trend stays used)."""
    if not items:
        return 0
    with get_db() as conn:
        with conn.cursor() as cur:
            for t in items:
                cur.execute(
                    """
                    INSERT INTO trend_items (source, external_id, title, summary, url, metric, published_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (source, external_id) DO UPDATE SET
                        metric = EXCLUDED.metric, fetched_at = now(),
                        summary = COALESCE(EXCLUDED.summary, trend_items.summary),
                        status = CASE WHEN trend_items.status IN ('scored', 'new') THEN 'new'
                                      ELSE trend_items.status END
                    """,
                    (t.source, t.external_id, t.title, t.summary or None, t.url or None, t.metric, t.published_at),
                )
    return len(items)


def add_calendar_event(key: str, title: str, summary: str, when: date) -> None:
    store([TrendIn(source="calendar", external_id=key, title=title, summary=summary, metric=100.0,
                   published_at=datetime(when.year, when.month, when.day, tzinfo=timezone.utc))])


async def ingest(sources: tuple[str, ...] = SOURCES) -> dict[str, int]:
    """Fetch every due source; returns items stored per source (-1 = not due)."""
    import asyncio

    result: dict[str, int] = {}
    for source in sources:
        if not await asyncio.to_thread(due, source):
            result[source] = -1
            continue
        items = await fetch(source)
        result[source] = await asyncio.to_thread(store, items)
    return result
