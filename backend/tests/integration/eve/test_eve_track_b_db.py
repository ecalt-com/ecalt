"""EVE Phase 6 acceptance (plans/eve-visual-engine) on real Postgres
(local ecalt_test, migration 031):
- dry-run produces packs and approvals with nothing posted;
- hard-drop topics never become packs;
- the publisher cannot post when ENVIRONMENT != production;
- two-person rule, expiry, idempotency, partial success and the DLQ."""
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from app.core.config import settings
from app.core.database import get_db
from app.services import eve_cost_governor_service as gov
from app.services import eve_publisher_service as pub
from app.services import eve_track_b_service as tb
from app.services import eve_trend_sources as src
from app.services.eve_qa_service import GateResult

pytestmark = pytest.mark.schools_db

NOW = datetime.now(timezone.utc)
BRIEF = {"topic": "Artemis II", "angle": "How a crewed lunar flyby tests life support",
         "hook": "Four people are about to fly around the Moon.", "call_to_action": "Learn how on ECALT",
         "key_facts": [{"fact": "The mission lasts about 10 days"}, {"fact": "It carries 4 astronauts"}],
         "visual_query": "Orion spacecraft"}
VARIANTS = {p: {"text": f"Four astronauts will fly around the Moon on Artemis II ({p}).", "hashtags": ["Space"]}
            for p in tb.PLATFORMS}


@pytest.fixture
def bdb(db, monkeypatch):
    monkeypatch.setattr(settings, "EVE_TRACK_B_ENABLED", True)
    monkeypatch.setattr(settings, "EVE_TRACK_B_DRY_RUN", True)
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    gov.clear_caches()
    yield db
    gov.clear_caches()


def _seed_trends():
    src.store([
        src.TrendIn("nasa_rss", "g-artemis", "Artemis II crew ready for lunar flyby",
                    "Artemis II will carry 4 astronauts on a mission of about 10 days around the Moon.",
                    "https://nasa.gov/a2", 10, NOW),
        src.TrendIn("esa_rss", "g-esa-artemis", "Artemis II crew ready for flyby of the Moon",
                    "ESA's service module powers Orion.", "https://esa.int/a2", 9, NOW),
        src.TrendIn("wikipedia_top", "2026_election_in_Kerala", "2026 election in Kerala", "", "", 90000, NOW),
        src.TrendIn("wikipedia_top", "Deaths_in_2026", "Deaths in 2026", "", "", 80000, NOW),
        src.TrendIn("wikipedia_top", "Murder_of_X", "Murder of X", "", "", 70000, NOW),
    ])


def _mocks():
    async def complete(interaction, system, user, max_tokens=6000):
        return (json.dumps(BRIEF if interaction == "eve_trend_brief" else VARIANTS), 0.01)

    return [
        patch.object(tb, "_complete", new=complete),
        patch("app.services.eve_qa_service.safety_gate", new=AsyncMock(return_value=GateResult("safety", True, hard=True))),
        patch.object(tb, "pick_visual", new=AsyncMock(return_value=(None, 0.0))),
        patch.object(pub.TelegramPublisher, "publish", new=AsyncMock(side_effect=AssertionError("posted!"))),
        patch.object(pub.LinkedInPublisher, "publish", new=AsyncMock(side_effect=AssertionError("posted!"))),
        patch.object(pub.FacebookPublisher, "publish", new=AsyncMock(side_effect=AssertionError("posted!"))),
    ]


async def _pipeline():
    ctx = _mocks()
    for m in ctx:
        m.start()
    try:
        return await tb.run_pipeline(ingest=False)
    finally:
        for m in reversed(ctx):
            m.stop()


def _rows(sql, params=()):
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]


@pytest.mark.asyncio
async def test_dry_run_end_to_end_posts_nothing(bdb, monkeypatch):
    _seed_trends()
    summary = await _pipeline()
    assert summary["dropped"] == {"politics": 1, "tragedy": 2}
    packs = tb.list_packs("pending_approval")
    assert len(packs) == 1  # the two Artemis items are one cluster
    pack = packs[0]
    assert pack["brief"]["audience"] == "adults" and pack["dry_run"] is True
    assert pack["trend_source"] == "nasa_rss" and pack["approvals_needed"] == 1
    for p in tb.PLATFORMS:
        final = pack["variants"][p]["final"]
        assert "utm_source=" + p in final and final.endswith("Made with AI assistance")
    # Hard-drop topics never become packs.
    dropped = {r["title"]: r["drop_reason"] for r in _rows("SELECT title, drop_reason FROM trend_items "
                                                           "WHERE status = 'dropped'")}
    assert dropped == {"2026 election in Kerala": "politics", "Deaths in 2026": "tragedy", "Murder of X": "tragedy"}

    assert tb.decide(pack["id"], "admin-1", "approved")["status"] == "approved"
    ctx = _mocks()
    for m in ctx:
        m.start()
    try:
        result = await pub.publish_due()
    finally:
        for m in reversed(ctx):
            m.stop()
    assert result["published"][0]["receipts"] == {p: "dry_run" for p in tb.PLATFORMS}
    receipts = _rows("SELECT platform, status, attempts, last_error FROM publish_receipts ORDER BY platform")
    assert {r["status"] for r in receipts} == {"dry_run"} and {r["attempts"] for r in receipts} == {0}
    assert all("not production" in r["last_error"] for r in receipts)
    assert tb.list_packs()[0]["status"] == "published"

    # Run again: the same trend is in cooldown and the used item is not picked twice.
    summary = await _pipeline()
    assert summary["packs"] == []


@pytest.mark.asyncio
async def test_medium_sensitivity_needs_two_distinct_approvers(bdb):
    src.store([src.TrendIn("nasa_rss", "g-climate", "Climate satellite maps Arctic ice",
                           "Artemis II will carry 4 astronauts on a mission of about 10 days around the Moon.",
                           "", 10, NOW)])
    await _pipeline()
    pack = tb.list_packs("pending_approval")[0]
    assert pack["sensitivity"] == "medium" and pack["approvals_needed"] == 2
    assert tb.decide(pack["id"], "admin-1", "approved")["status"] == "pending_approval"
    with pytest.raises(tb.ApprovalError, match="already decided"):
        tb.decide(pack["id"], "admin-1", "approved")
    assert tb.decide(pack["id"], "admin-2", "approved", platforms=["telegram"])["status"] == "approved"


@pytest.mark.asyncio
async def test_any_rejection_rejects_and_expired_packs_never_publish(bdb):
    _seed_trends()
    await _pipeline()
    pack = tb.list_packs("pending_approval")[0]
    assert tb.decide(pack["id"], "admin-1", "rejected", note="off-brand")["status"] == "rejected"
    with pytest.raises(tb.ApprovalError, match="rejected"):
        tb.decide(pack["id"], "admin-2", "approved")
    # Expiry: a pending pack past expires_at is expired, never published.
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE content_packs SET status = 'pending_approval', expires_at = now() - interval '1 minute'")
    assert tb.expire_packs() == 1
    assert tb.list_packs()[0]["status"] == "expired"
    assert await pub.publish_pack(pack["id"]) == {"pack_id": pack["id"], "status": "expired", "receipts": {}}


@pytest.mark.asyncio
async def test_production_posting_is_idempotent_partial_and_dead_letters(bdb, monkeypatch):
    _seed_trends()
    await _pipeline()
    pack = tb.list_packs("pending_approval")[0]
    tb.decide(pack["id"], "admin-1", "approved")
    for k, v in {"ENVIRONMENT": "production", "EVE_TRACK_B_DRY_RUN": False, "EVE_TRACK_B_PLATFORMS": "telegram,facebook",
                 "TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHANNEL_ID": "@c", "FACEBOOK_PAGE_ID": "1",
                 "FACEBOOK_PAGE_TOKEN": "x"}.items():
        monkeypatch.setattr(settings, k, v)
    telegram = AsyncMock(return_value=("42", "https://t.me/c/42"))
    facebook = AsyncMock(side_effect=pub.PublishError("facebook HTTP 503", retryable=True))
    with patch.object(pub.TelegramPublisher, "publish", new=telegram), \
         patch.object(pub.FacebookPublisher, "publish", new=facebook):
        first = await pub.publish_pack(pack["id"])
        assert first["receipts"] == {"telegram": "posted", "linkedin": "skipped", "facebook": "failed"}
        assert first["status"] == "publishing"  # facebook will be retried
        second = await pub.publish_pack(pack["id"])
        third = await pub.publish_pack(pack["id"])
    assert second["receipts"]["telegram"] == "posted" and telegram.call_count == 1  # never posted twice
    assert third["receipts"]["facebook"] == "dead" and facebook.call_count == 3
    assert third["status"] == "partial"
    rows = {r["platform"]: r for r in _rows("SELECT platform, status, attempts, external_id FROM publish_receipts")}
    assert rows["telegram"]["external_id"] == "42" and rows["facebook"]["attempts"] == 3
    assert rows["linkedin"]["status"] == "skipped"


@pytest.mark.asyncio
async def test_kill_switch_stops_a_platform(bdb, monkeypatch):
    _seed_trends()
    await _pipeline()
    pack = tb.list_packs("pending_approval")[0]
    tb.decide(pack["id"], "admin-1", "approved", platforms=["telegram"])
    for k, v in {"ENVIRONMENT": "production", "EVE_TRACK_B_DRY_RUN": False, "EVE_TRACK_B_PLATFORMS": "telegram",
                 "TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHANNEL_ID": "@c"}.items():
        monkeypatch.setattr(settings, k, v)
    gov.set_kill_switch("publisher:telegram", True, "test")
    gov.clear_caches()
    with patch.object(pub.TelegramPublisher, "publish", new=AsyncMock(side_effect=AssertionError("posted!"))):
        out = await pub.publish_pack(pack["id"])
    assert out["receipts"] == {"telegram": "skipped"} and out["status"] == "failed"


def test_calendar_and_rate_limit_rows(bdb):
    src.add_calendar_event("jee-main-2027", "JEE Main 2027 session 1", "Exam window opens",
                           (NOW + timedelta(days=5)).date())
    rows = _rows("SELECT source, title, metric FROM trend_items WHERE source = 'calendar'")
    assert rows == [{"source": "calendar", "title": "JEE Main 2027 session 1", "metric": 100.0}]
    assert src.due("nasa_rss") is True
    src.store([src.TrendIn("nasa_rss", "x", "Some news")])
    assert src.due("nasa_rss") is False
