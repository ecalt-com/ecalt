"""EVE Phase 6 (plans/eve-visual-engine): Track B pipeline and publisher,
pure logic with the database, network and models mocked."""
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from app.core.config import settings
from app.services import eve_publisher_service as pub
from app.services import eve_track_b_service as tb
from app.services import eve_trend_sources as src

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)


# ── Hard-drop list (acceptance: every hard-drop topic is blocked) ──────────────

@pytest.mark.parametrize("title,reason", [
    ("2026 Bihar Legislative Assembly election", "politics"),
    ("Donald Trump", "politics"),
    ("Russian invasion of Ukraine", "politics"),
    ("Pope Leo XIV", "religion"),
    ("Diwali celebrations at the temple", "religion"),
    ("Deaths in December 2026", "tragedy"),
    ("Air India Flight 171 crash", "tragedy"),
    ("2026 Myanmar earthquake", "tragedy"),
    ("Murder of a tech CEO", "tragedy"),
    ("Actor arrested by police", "crime"),
    ("OnlyFans", "adult"),
    ("Cocaine bust", "drugs"),
    ("Celebrity divorce explained", "gossip"),
    ("Children's toy recall", "minors"),
    ("Teen coding prodigy", "minors"),
    ("IPL auction live", "gambling"),
])
def test_hard_drop_topics_are_blocked(title, reason):
    s = tb.screen(title)
    assert s.verdict == "drop" and s.reason == reason


@pytest.mark.parametrize("title", ["James Webb Space Telescope finds water vapour", "Fibonacci sequence",
                                   "Artemis II crew walks out to the launch pad", "Photosynthesis"])
def test_learning_topics_pass(title):
    assert tb.screen(title).verdict == "low"


@pytest.mark.parametrize("title", ["Climate change in the Arctic", "How mRNA vaccines work", "AI in astronomy",
                                   "Inflation explained"])
def test_sensitive_topics_need_two_approvers(title):
    assert tb.screen(title).verdict == "medium"


def test_screen_reads_summary_too():
    assert tb.screen("A quiet morning", "the victims were named").verdict == "drop"


# ── Clusters, scores, selection ───────────────────────────────────────────────

def _item(i, title, source="nasa_rss", metric=10, published=NOW, summary=""):
    return {"id": f"id{i}", "source": source, "external_id": f"e{i}", "title": title, "summary": summary,
            "url": "", "metric": metric, "published_at": published}


def test_cluster_groups_near_duplicates_only():
    items = [_item(1, "Artemis II crew walks out to launch pad"),
             _item(2, "Artemis II crew walks to the launch pad", source="esa_rss"),
             _item(3, "Fibonacci sequence", source="wikipedia_top")]
    clusters = tb.cluster_items(items)
    assert sorted(len(c.items) for c in clusters) == [1, 2]
    space = next(c for c in clusters if len(c.items) == 2)
    assert space.category == "space"


def test_curriculum_match_links_a_journey():
    journeys = [{"id": "j1", "title": "The Fibonacci sequence in nature", "tags": ["maths", "patterns"]},
                {"id": "j2", "title": "Cooking basics", "tags": []}]
    journey, fit = tb.curriculum_match(tb.tokens("Fibonacci sequence"), journeys)
    assert journey["id"] == "j1" and fit > 0.3
    assert tb.curriculum_match(tb.tokens("Volcano"), journeys)[0] is None


def test_score_rubric_is_deterministic_and_bounded():
    items = [_item(1, "Artemis II launch", metric=100), _item(2, "Artemis II launch window", source="esa_rss")]
    clusters = tb.cluster_items(items)
    pct = tb._rank_percentiles(items)
    journeys = [{"id": "j9", "title": "Artemis launch and the Moon", "tags": []}]
    s1, d1 = tb.score_cluster(clusters[0], pct, journeys, NOW)
    s2, d2 = tb.score_cluster(clusters[0], pct, journeys, NOW)
    assert s1 == s2 and 0 <= s1 <= 100
    assert d1["corroboration"] == 10 and d1["recency"] == 10 and d1["authority"] == 15
    assert d1["journey_id"] == "j9"
    old = tb.cluster_items([_item(3, "Artemis II launch", published=NOW - timedelta(days=10))])
    assert tb.score_cluster(old[0], tb._rank_percentiles(old[0].items), [], NOW)[1]["recency"] == 0


def test_calendar_items_score_recency_only_when_upcoming():
    soon = tb.cluster_items([_item(1, "JEE Main exam", source="calendar", published=NOW + timedelta(days=5))])
    past = tb.cluster_items([_item(2, "JEE Main exam", source="calendar", published=NOW - timedelta(days=1))])
    assert tb.score_cluster(soon[0], {}, [], NOW)[1]["recency"] == 10
    assert tb.score_cluster(past[0], {}, [], NOW)[1]["recency"] == 0


def test_select_diversity_cooldown_and_minimum():
    def c(key, source):
        return tb.Cluster(key=key, items=[_item(key, key, source=source)])
    scored = [(c("a", "nasa_rss"), 90, {}), (c("b", "esa_rss"), 85, {}), (c("c", "wikipedia_top"), 70, {}),
              (c("d", "youtube_trending"), 30, {}), (c("e", "calendar"), 80, {})]
    chosen = tb.select(scored, 2, 40, recent_clusters=set(), recent_categories=set())
    assert [x[0].key for x in chosen] == ["a", "e"]  # b is the same category as a
    chosen = tb.select(scored, 3, 40, recent_clusters={"a"}, recent_categories={"exams"})
    assert [x[0].key for x in chosen] == ["b", "c", "e"]  # a in cooldown; exams only once nothing else is left
    assert tb.select(scored, 5, 95, set(), set()) == []


# ── Brief, variants, links ────────────────────────────────────────────────────

BRIEF = {"topic": "Artemis II", "angle": "How a crewed lunar flyby tests life support",
         "hook": "Four people are about to fly around the Moon.", "call_to_action": "Learn how on ECALT",
         "key_facts": [{"fact": "The mission lasts about 10 days", "source_url": "https://nasa.gov/a"},
                       {"fact": "It carries 4 astronauts", "source_url": "https://nasa.gov/a"}],
         "visual_query": "Orion spacecraft", "audience": "teens"}
SOURCE = "Artemis II will carry 4 astronauts on a mission of about 10 days around the Moon."


def test_brief_audience_is_always_adults():
    assert tb.TrendBrief.model_validate(BRIEF).audience == "adults"


def test_ungrounded_numbers_are_found():
    brief = tb.TrendBrief.model_validate(BRIEF)
    assert tb.ungrounded_facts(brief, SOURCE) == []
    assert tb.ungrounded_facts(brief, "Artemis II carries 4 astronauts.") == ["The mission lasts about 10 days"]


@pytest.mark.asyncio
async def test_build_brief_retries_with_the_grounding_error():
    bad = {**BRIEF, "key_facts": [{"fact": "It costs 4.1 billion dollars"}, BRIEF["key_facts"][1]]}
    with patch.object(tb, "_complete", new=AsyncMock(side_effect=[(json.dumps(bad), 0.01), (json.dumps(BRIEF), 0.01)])) as c:
        brief, cents = await tb.build_brief({"title": "Artemis II", "url": ""}, SOURCE)
    assert brief.topic == "Artemis II" and cents == 0.02
    assert "numbers not in the source" in c.call_args_list[1].args[2]


def test_deep_link_has_utm_and_prefers_a_journey(monkeypatch):
    monkeypatch.setattr(settings, "FRONTEND_URL", "https://ecalt.example/")
    link = tb.deep_link("linkedin", "p1", "j1", "x")
    assert link.startswith("https://ecalt.example/journey/j1?")
    assert "utm_source=linkedin" in link and "utm_medium=social" in link and "utm_content=p1" in link
    assert tb.deep_link("telegram", "p1", None, "Artemis II").startswith("https://ecalt.example/explore?q=Artemis+II&")


def test_compose_adds_link_tags_and_ai_label():
    v = tb.Variant(text="Four people fly round the Moon.", hashtags=["#Space", "space", "Moon!", "a", "b"])
    assert v.hashtags == ["Space", "Moon", "a", "b"]
    out = tb.compose(v, {"max_hashtags": 2, "allows_links": True, "ai_label": "AI-assisted"}, "https://l")
    assert out == "Four people fly round the Moon.\n\nhttps://l\n\n#Space #Moon\n\nAI-assisted"


SPECS = {"telegram": {"platform": "telegram", "max_chars": 300, "max_hashtags": 2, "allows_links": True,
                      "ai_label": "AI-assisted"}}


@pytest.mark.asyncio
async def test_variants_over_the_limit_are_retried():
    long = {"telegram": {"text": "x" * 400, "hashtags": []}}
    ok = {"telegram": {"text": "Four people are about to fly round the Moon.", "hashtags": ["Space"]}}
    with patch.object(tb, "_complete", new=AsyncMock(side_effect=[(json.dumps(long), 0.0), (json.dumps(ok), 0.0)])) as c:
        out, _ = await tb.build_variants(tb.TrendBrief.model_validate(BRIEF), SPECS, {"telegram": "https://l"})
    assert "limit 300" in c.call_args_list[1].args[2]
    assert out["telegram"]["final"].endswith("AI-assisted") and "https://l" in out["telegram"]["final"]


@pytest.mark.asyncio
async def test_variant_with_a_link_inside_text_is_refused():
    linky = {"telegram": {"text": "Read more at https://evil.example now please", "hashtags": []}}
    with patch.object(tb, "_complete", new=AsyncMock(return_value=(json.dumps(linky), 0.0))):
        with pytest.raises(ValueError, match="contains a link"):
            await tb.build_variants(tb.TrendBrief.model_validate(BRIEF), SPECS, {"telegram": ""})


@pytest.mark.asyncio
async def test_pipeline_is_off_without_the_flag(monkeypatch):
    monkeypatch.setattr(settings, "EVE_TRACK_B_ENABLED", False)
    assert "skipped" in await tb.run_pipeline()


# ── Trend sources ─────────────────────────────────────────────────────────────

RSS = """<rss><channel><item><title>Artemis II rolls out</title><link>https://nasa.gov/a2</link>
<guid>g1</guid><description>&lt;p&gt;The rocket moved.&lt;/p&gt;</description>
<pubDate>Sat, 05 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>"""


def test_parse_feed_items():
    items = src.parse_feed_items(RSS, "nasa_rss")
    assert len(items) == 1
    t = items[0]
    assert (t.external_id, t.title, t.summary, t.url) == ("g1", "Artemis II rolls out", "The rocket moved.",
                                                          "https://nasa.gov/a2")
    assert t.published_at.year == 2026
    assert src.parse_feed_items('<!DOCTYPE x [<!ENTITY a "b">]><rss/>', "nasa_rss") == []


@pytest.mark.asyncio
async def test_wikipedia_top_skips_evergreen_pages():
    body = {"items": [{"articles": [{"article": "Main_Page", "views": 9e6}, {"article": "Special:Search", "views": 1e6},
                                    {"article": "Artemis_II", "views": 50000}, {"article": "Deaths_in_2026", "views": 1}]}]}
    with patch.object(src, "_get", new=AsyncMock(return_value=json.dumps(body))):
        items = await src.fetch_wikipedia_top()
    assert [i.title for i in items] == ["Artemis II"] and items[0].metric == 50000


@pytest.mark.asyncio
async def test_youtube_needs_a_key(monkeypatch):
    monkeypatch.setattr(settings, "YOUTUBE_API_KEY", "")
    with patch.object(src, "_get", new=AsyncMock()) as get:
        assert await src.fetch_youtube_trending() == []
    get.assert_not_called()


def test_sources_are_rate_limited():
    with patch.object(src, "last_fetched", return_value=NOW - timedelta(hours=2)):
        assert src.due("nasa_rss", NOW) is False
        assert src.due("wikipedia_top", NOW) is False
    with patch.object(src, "last_fetched", return_value=NOW - timedelta(hours=7)):
        assert src.due("nasa_rss", NOW) is True
    with patch.object(src, "last_fetched", return_value=None):
        assert src.due("youtube_trending", NOW) is True


# ── Publisher guard (acceptance: cannot post when ENV != prod) ─────────────────

@pytest.fixture
def prod_ready(monkeypatch):
    for k, v in {"ENVIRONMENT": "production", "EVE_TRACK_B_ENABLED": True, "EVE_TRACK_B_DRY_RUN": False,
                 "EVE_TRACK_B_PLATFORMS": "telegram", "TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHANNEL_ID": "@c"}.items():
        monkeypatch.setattr(settings, k, v)
    monkeypatch.setattr(pub.governor, "_tripped_switches", lambda: {})


def test_guard_allows_only_a_fully_configured_production(prod_ready):
    assert pub.guard("telegram") == ("post", "")


@pytest.mark.parametrize("env", ["development", "staging", "dev", "test"])
def test_guard_refuses_outside_production(prod_ready, monkeypatch, env):
    monkeypatch.setattr(settings, "ENVIRONMENT", env)
    action, reason = pub.guard("telegram")
    assert action == "dry_run" and "not production" in reason


@pytest.mark.parametrize("change,expected", [
    ({"EVE_TRACK_B_DRY_RUN": True}, "dry_run"),
    ({"EVE_TRACK_B_ENABLED": False}, "dry_run"),
    ({"EVE_TRACK_B_PLATFORMS": "linkedin"}, "skipped"),
    ({"TELEGRAM_BOT_TOKEN": ""}, "skipped"),
])
def test_guard_other_refusals(prod_ready, monkeypatch, change, expected):
    for k, v in change.items():
        monkeypatch.setattr(settings, k, v)
    assert pub.guard("telegram")[0] == expected


@pytest.mark.parametrize("scope", ["eve", "track:B", "publisher:telegram"])
def test_guard_kill_switches(prod_ready, monkeypatch, scope):
    monkeypatch.setattr(pub.governor, "_tripped_switches", lambda: {scope: "stop"})
    assert pub.guard("telegram") == ("skipped", f"kill switch {scope}")


def test_guard_fails_closed_on_unreadable_switches(prod_ready, monkeypatch):
    def boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(pub.governor, "_tripped_switches", boom)
    assert pub.guard("telegram")[0] == "skipped"


def test_default_settings_never_post():
    from app.core.config import Settings
    s = Settings(_env_file=None)
    assert s.EVE_TRACK_B_ENABLED is False and s.EVE_TRACK_B_DRY_RUN is True and s.EVE_TRACK_B_PLATFORMS == ""


@pytest.mark.asyncio
async def test_telegram_publisher_uses_photo_caption_when_short(monkeypatch, prod_ready):
    class Resp:
        status_code = 200
        text = ""
        def json(self):
            return {"result": {"message_id": 7, "chat": {"username": "ecalt"}}}
    with patch.object(pub, "_post", new=AsyncMock(return_value=Resp())) as post:
        out = await pub.TelegramPublisher().publish(pub.Post("hi", "https://l", "https://img", "T"))
    assert out == ("7", "https://t.me/ecalt/7")
    assert post.call_args.args[0].endswith("/sendPhoto")


def test_http_errors_are_retryable_only_for_429_and_5xx():
    class R:
        def __init__(self, code):
            self.status_code, self.text = code, "nope"
    with pytest.raises(pub.PublishError) as e:
        pub._raise_for(R(503), "x")
    assert e.value.retryable
    with pytest.raises(pub.PublishError) as e:
        pub._raise_for(R(403), "x")
    assert not e.value.retryable


def test_admin_kill_switch_accepts_publisher_scope():
    from app.api.v1.endpoints.admin_eve import _SCOPE_PREFIXES
    assert "publisher:" in _SCOPE_PREFIXES


def test_scheduler_has_track_b_jobs():
    from app.services import scheduler
    with patch.object(scheduler.scheduler, "add_job") as add:
        scheduler.setup_scheduler()
    ids = [c.kwargs["id"] for c in add.call_args_list]
    assert "eve_track_b_pipeline" in ids and "eve_track_b_publish" in ids


def test_variant_needs_text():
    with pytest.raises(ValidationError):
        tb.Variant(text="short")
