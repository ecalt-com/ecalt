"""EVE Phase 1 cost governor (plans/eve-visual-engine): cap arithmetic,
the disabled pass-through, kill switches, the circuit breaker and alert
thresholds. Pure logic; the atomic reserve against real Postgres is in
tests/integration/eve/test_eve_governor_db.py."""
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.config import settings
from app.services import eve_cost_governor_service as gov

CFG = dict(gov.DEFAULT_BUDGET_CONFIG)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    gov.clear_caches()
    gov.reset_breakers()
    monkeypatch.setattr(settings, "EVE_COST_GOVERNOR_ENABLED", False)
    yield
    gov.clear_caches()
    gov.reset_breakers()


class TestMonthlyCaps:
    def test_floor_applies_while_revenue_is_small(self):
        caps = gov.monthly_caps(CFG, revenue_cents=2000)  # $20 MRR -> 5% = 100c < $50 floor
        assert caps["pool"] == 5000
        assert caps["B"] == 1500  # $15 allowance, under 30% of $50
        assert caps["A"] == 3500

    def test_share_takes_over_above_the_floor(self):
        caps = gov.monthly_caps(CFG, revenue_cents=2_000_000)  # $20k MRR -> 5% = $1,000
        assert caps["pool"] == 100_000
        assert caps["B"] == 1500
        assert caps["A"] == 98_500

    def test_track_b_never_exceeds_its_share_of_the_pool(self):
        cfg = {**CFG, "track_b_monthly_cents": 10_000}
        caps = gov.monthly_caps(cfg, revenue_cents=0)
        assert caps["B"] == pytest.approx(1500)  # 30% of the $50 floor
        assert caps["A"] == pytest.approx(3500)


class TestDailyCaps:
    def test_burst_is_twice_the_average_day(self):
        today = date(2026, 12, 10)  # 31-day month
        caps = gov.daily_caps("A", 0, today, CFG, revenue_cents=0)
        assert caps["*"] == pytest.approx(3500 / 31 * 2)
        assert caps["T2"] == pytest.approx(caps["*"] * 0.6)

    def test_month_remainder_limits_the_day(self):
        caps = gov.daily_caps("A", 3450, date(2026, 12, 30), CFG, revenue_cents=0)
        assert caps["*"] == pytest.approx(50)

    def test_spent_month_gives_zero_not_negative(self):
        caps = gov.daily_caps("A", 9999, date(2026, 12, 30), CFG, revenue_cents=0)
        assert caps["*"] == 0
        assert caps["T2"] == 0


class TestDisabled:
    def test_reserve_passes_through_without_touching_the_db(self):
        with patch("app.services.eve_cost_governor_service.get_db") as get_db:
            res, crossings = gov.reserve("A", "T2", 1.1, "openai")
        assert res is not None and res.governed is False
        assert crossings == []
        get_db.assert_not_called()

    def test_settle_release_record_and_track_open_are_noops(self):
        with patch("app.services.eve_cost_governor_service.get_db") as get_db:
            res, _ = gov.reserve("A", "T2", 1.0)
            gov.settle(res, 2.0)
            gov.release(res)
            assert gov.record_spend("A", "brief", 0.5) == []
            assert gov.track_open("A") is True
        get_db.assert_not_called()

    def test_bad_track_or_total_tier_is_rejected(self):
        with pytest.raises(ValueError):
            gov.reserve("C", "T2", 1)
        with pytest.raises(ValueError):
            gov.reserve("A", "*", 1)


class TestKillSwitchesAndBreaker:
    def test_tripped_switch_denies_before_any_ledger_work(self, monkeypatch):
        monkeypatch.setattr(settings, "EVE_COST_GOVERNOR_ENABLED", True)
        monkeypatch.setattr(gov, "_tripped_switches", lambda: {"tier:T2": "manual"})
        with patch("app.services.eve_cost_governor_service.get_db") as get_db:
            res, _ = gov.reserve("A", "T2", 1.0)
        assert res is None
        get_db.assert_not_called()

    @pytest.mark.parametrize("scope", ["eve", "track:A", "tier:T2", "provider:openai"])
    def test_every_scope_covers_the_call(self, monkeypatch, scope):
        monkeypatch.setattr(gov, "_tripped_switches", lambda: {scope: ""})
        assert gov.blocked_reason("A", "T2", "openai") == scope

    def test_other_track_switch_does_not_block(self, monkeypatch):
        monkeypatch.setattr(gov, "_tripped_switches", lambda: {"track:B": ""})
        assert gov.blocked_reason("A", "T2", "openai") is None

    def test_switch_read_failure_fails_closed_for_spending(self, monkeypatch):
        monkeypatch.setattr(settings, "EVE_COST_GOVERNOR_ENABLED", True)

        def boom():
            raise RuntimeError("db down")
        monkeypatch.setattr(gov, "_tripped_switches", boom)
        res, _ = gov.reserve("A", "T2", 1.0)
        assert res is None

    def test_switch_read_failure_fails_open_for_planning(self, monkeypatch):
        monkeypatch.setattr(settings, "EVE_COST_GOVERNOR_ENABLED", True)

        def boom():
            raise RuntimeError("db down")
        monkeypatch.setattr(gov, "_tripped_switches", boom)
        assert gov.track_open("A") is True

    def test_breaker_opens_over_20_percent_errors_and_recovers(self, monkeypatch):
        clock = [1000.0]
        monkeypatch.setattr(gov.time, "monotonic", lambda: clock[0])
        for ok in (True, True, True, False, False):  # 2/5 = 40%
            gov.record_provider_result("openai", ok)
        assert gov.provider_available("openai") is False
        clock[0] += gov.BREAKER_COOLDOWN_SECONDS + 1
        assert gov.provider_available("openai") is True

    def test_breaker_needs_a_minimum_number_of_calls(self):
        gov.record_provider_result("openai", False)
        gov.record_provider_result("openai", False)
        assert gov.provider_available("openai") is True

    def test_open_breaker_denies_reserve(self, monkeypatch):
        monkeypatch.setattr(settings, "EVE_COST_GOVERNOR_ENABLED", True)
        monkeypatch.setattr(gov, "provider_available", lambda p: False)
        res, _ = gov.reserve("A", "T2", 1.0, "openai")
        assert res is None


class TestCrossings:
    def _cur(self, newly_inserted):
        cur = MagicMock()
        cur.fetchone.side_effect = [{"threshold": 1} if n else None for n in newly_inserted]
        return cur

    def test_only_reached_thresholds_are_attempted(self):
        cur = self._cur([True, True])
        crossings = gov._new_crossings(cur, date(2026, 12, 6), "A", 85, 100)
        assert [c.threshold for c in crossings] == [50, 80]
        assert cur.execute.call_count == 2

    def test_already_sent_thresholds_are_not_repeated(self):
        cur = self._cur([False, False, True])
        crossings = gov._new_crossings(cur, date(2026, 12, 6), "A", 100, 100)
        assert [c.threshold for c in crossings] == [100]

    def test_zero_cap_with_spend_counts_as_100(self):
        cur = self._cur([True, True, True])
        assert len(gov._new_crossings(cur, date(2026, 12, 6), "A", 1, 0)) == 3


class TestGlobalCheck:
    @pytest.mark.asyncio
    async def test_breach_trips_t2_once_and_alerts(self, monkeypatch):
        monkeypatch.setattr(gov, "global_spend_status", lambda: {"breach": True, "spend_cents": 50, "revenue_mtd_cents": 100})
        monkeypatch.setattr(gov, "list_kill_switches", lambda: [])
        set_switch = MagicMock()
        monkeypatch.setattr(gov, "set_kill_switch", set_switch)
        alerts = AsyncMock()
        monkeypatch.setattr(gov, "send_alerts", alerts)
        cur = MagicMock()
        cur.fetchone.return_value = {"threshold": 100}
        conn = MagicMock()
        conn.__enter__.return_value.cursor.return_value.__enter__.return_value = cur
        monkeypatch.setattr(gov, "get_db", lambda: conn)
        await gov.run_global_check()
        set_switch.assert_called_once_with("tier:T2", True, gov.GLOBAL_CAP_REASON, "eve_global_check")
        alerts.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_recovery_lifts_only_its_own_switch(self, monkeypatch):
        monkeypatch.setattr(gov, "global_spend_status", lambda: {"breach": False})
        set_switch = MagicMock()
        monkeypatch.setattr(gov, "set_kill_switch", set_switch)

        monkeypatch.setattr(gov, "list_kill_switches", lambda: [{"scope": "tier:T2", "tripped": True, "reason": "manual"}])
        await gov.run_global_check()
        set_switch.assert_not_called()

        monkeypatch.setattr(gov, "list_kill_switches",
                            lambda: [{"scope": "tier:T2", "tripped": True, "reason": gov.GLOBAL_CAP_REASON}])
        await gov.run_global_check()
        set_switch.assert_called_once_with("tier:T2", False, None, "eve_global_check")

    def test_no_revenue_means_floor_mode_not_breach(self, monkeypatch):
        monkeypatch.setattr(gov, "get_budget_config", lambda: CFG)
        monkeypatch.setattr(gov, "monthly_revenue_cents", lambda cfg=None: 0.0)
        cur = MagicMock()
        cur.fetchone.side_effect = [{"s": 500.0}, {"s": 10.0}]
        conn = MagicMock()
        conn.__enter__.return_value.cursor.return_value.__enter__.return_value = cur
        monkeypatch.setattr(gov, "get_db", lambda: conn)
        status = gov.global_spend_status(date(2026, 12, 6))
        assert status["spend_cents"] == 510.0
        assert status["ratio_pct"] is None and status["breach"] is False


class TestCostTables:
    def test_quality_specific_image_cost(self):
        from app.services.provider_service import cost_for_images
        assert cost_for_images("gpt-image-1-mini", 1, "low") == 0.5
        assert cost_for_images("gpt-image-1-mini", 1, "medium") == 1.1
        assert cost_for_images("gpt-image-1-mini") == 1.1
        assert cost_for_images("gpt-image-1", 2, "low") == 8.4  # unknown pair -> medium price
