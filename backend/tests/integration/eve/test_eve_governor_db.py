"""EVE Phase 1 acceptance (plans/eve-visual-engine): the cost governor
against real Postgres (local ecalt_test only, migration 027 applied by the
harness). Concurrent reservations must never overspend."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.core.config import settings
from app.services import eve_cost_governor_service as gov

pytestmark = pytest.mark.schools_db


@pytest.fixture
def governed(db, monkeypatch):
    monkeypatch.setattr(settings, "EVE_COST_GOVERNOR_ENABLED", True)
    gov.clear_caches()
    gov.reset_breakers()
    yield db
    gov.clear_caches()


def _set_daily_cap(monkeypatch, cents: float):
    monkeypatch.setattr(gov, "daily_caps", lambda track, before, today, cfg=None, revenue_cents=None:
                        {"*": cents, "T2": cents})


def _ledger(db, tier):
    with db.cursor() as cur:
        cur.execute("SELECT spent_cents, calls FROM eve_spend_ledger WHERE track = 'A' AND tier = %s", (tier,))
        row = cur.fetchone()
        return (float(row[0]), row[1]) if row else (0.0, 0)


def test_concurrent_reservations_never_exceed_the_cap(governed, monkeypatch):
    _set_daily_cap(monkeypatch, 10.0)
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: gov.reserve("A", "T2", 1.0)[0], range(30)))
    granted = [r for r in results if r is not None]
    assert len(granted) == 10
    assert _ledger(governed, "*") == (10.0, 10)
    assert _ledger(governed, "T2") == (10.0, 10)


def test_settle_and_release_adjust_the_ledger(governed, monkeypatch):
    _set_daily_cap(monkeypatch, 10.0)
    a, _ = gov.reserve("A", "T2", 2.0)
    b, _ = gov.reserve("A", "T2", 2.0)
    gov.settle(a, 1.5)
    gov.release(b)
    assert _ledger(governed, "*") == (1.5, 1)


def test_tier_cap_is_enforced_inside_the_track_total(governed, monkeypatch):
    monkeypatch.setattr(gov, "daily_caps", lambda *a, **k: {"*": 10.0, "T2": 3.0})
    assert gov.reserve("A", "T2", 2.0)[0] is not None
    assert gov.reserve("A", "T2", 2.0)[0] is None       # T2 would be 4 > 3
    assert gov.reserve("A", "brief", 2.0)[0] is not None  # total 4 <= 10


def test_thresholds_alert_once_per_day(governed, monkeypatch):
    _set_daily_cap(monkeypatch, 10.0)
    _, c1 = gov.reserve("A", "T2", 5.0)
    _, c2 = gov.reserve("A", "T2", 3.0)
    _, c3 = gov.reserve("A", "T2", 2.0)
    _, c4 = gov.reserve("A", "T2", 1.0)  # denied at the cap; 100% already sent
    assert [c.threshold for c in c1] == [50]
    assert [c.threshold for c in c2] == [80]
    assert [c.threshold for c in c3] == [100]
    assert c4 == []


def test_kill_switch_round_trip_and_config_from_db(governed):
    gov.set_kill_switch("tier:T2", True, "test", "admin-1")
    assert gov.reserve("A", "T2", 0.1)[0] is None
    assert gov.reserve("A", "brief", 0.1)[0] is not None
    gov.set_kill_switch("tier:T2", False, None, "admin-1")
    assert gov.reserve("A", "T2", 0.1)[0] is not None

    gov.set_budget_config("pool_floor_cents", 9000)
    assert gov.get_budget_config()["pool_floor_cents"] == 9000


def test_budget_status_and_track_open(governed, monkeypatch):
    _set_daily_cap(monkeypatch, 1.0)
    assert gov.track_open("A") is True
    gov.record_spend("A", "brief", 1.0)
    assert gov.track_open("A") is False
    status = gov.budget_status()
    assert status["enabled"] is True
    assert {"track": "A", "tier": "brief", "spent_cents": 1.0, "calls": 1} in status["ledger_today"]


def test_revenue_counts_only_paid_subscriptions(governed):
    with governed.cursor() as cur:
        cur.execute(
            "INSERT INTO plan_configs (plan_id, name, base_price_cents, token_budget_cents, base_price_inr_paise) VALUES "
            "('eve_ind', 'Ind', 1000, 760, 69900) ON CONFLICT (plan_id) DO NOTHING"
        )
        cur.execute("INSERT INTO users (uid, email) VALUES ('eu1', 'a@x'), ('eu2', 'b@x'), ('eu3', 'c@x') ON CONFLICT DO NOTHING")
        cur.execute(
            "INSERT INTO subscriptions (uid, plan_id, status, payment_gateway, stripe_subscription_id, razorpay_last_payment_id) VALUES "
            "('eu1', 'eve_ind', 'active', 'stripe', 'sub_1', NULL),"
            "('eu2', 'eve_ind', 'active', 'razorpay', NULL, 'pay_1'),"
            "('eu3', 'eve_ind', 'active', 'stripe', NULL, NULL)"  # no payment reference: coupon/admin grant
        )
    gov.clear_caches()
    revenue = gov.monthly_revenue_cents()
    assert revenue == pytest.approx(1000 + 69900 / 85)
