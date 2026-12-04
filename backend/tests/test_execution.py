from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.execution import Engine, quote_fill, run_backtest
from app.strategies import Costs, Risk, load_strategies
from app.tokens import Snapshot


T0 = datetime(2026, 10, 1, tzinfo=UTC)


def tick(minute, *, mint="mint", pool="pool", price=1.0, **kwargs):
    return Snapshot(
        mint=mint, pool=pool, symbol=mint.upper(), name=mint, first_pool_at=T0,
        observed_at=T0 + timedelta(minutes=minute), price_usd=price,
        **{
            "liquidity_usd": 80_000,
            "price_change_5m_pct": 6.0,
            "top_holder_pct": 20,
            "mint_authority_revoked": True,
            "honeypot": "pass",
            "status": "active",
            **kwargs,
        },
    )


@pytest.fixture
def strategy():
    config = load_strategies()["launch-momentum"]
    return config.model_copy(update={"costs": Costs(failed_transaction_rate=0)})


def test_hard_limits_and_unknown_risk(strategy):
    with pytest.raises(ValidationError):
        Risk(min_liquidity_usd=19_999)
    with pytest.raises(ValidationError):
        Risk(min_age_minutes=14)
    with pytest.raises(ValidationError):
        Risk(max_top_holder_pct=36)
    engine = Engine(strategy)
    assert engine.step(tick(10))[0]["reason"] == "token_age_below_minimum"
    assert engine.step(tick(16, top_holder_pct=None))[0]["type"] == "blocked"
    assert engine.step(tick(17, mint_authority_revoked=False))[0]["type"] == "blocked"
    assert engine.step(tick(18, honeypot="unknown"))[0]["type"] == "blocked"
    assert engine.step(tick(19, liquidity_usd=19_999))[0]["type"] == "blocked"
    assert engine.step(tick(20, price_change_5m_pct=None)) == []


def test_delayed_fill_uses_next_fresh_observation_of_exact_pool(strategy):
    engine = Engine(strategy)
    signal = engine.step(tick(20, recorded_at=T0 + timedelta(minutes=22)))[0]
    assert signal["type"] == "signal"
    assert signal["fill_eligible_at"] == (T0 + timedelta(minutes=23)).isoformat()
    assert engine.step(tick(21, price=0.4, recorded_at=T0 + timedelta(minutes=23))) == []
    assert engine.step(tick(24, pool="other", price=0.3)) == []
    fill = engine.step(tick(25, price=1.25))[0]
    assert fill["type"] == "filled"
    assert fill["order_id"] == signal["order_id"]
    assert fill["mid_price_usd"] == 1.25
    assert fill["execution_price_usd"] > 1.25


def test_fill_rechecks_safety_and_score_blocks_only_candidates(strategy):
    engine = Engine(strategy)
    assert engine.step(tick(20), minimum_score=0.6)[0]["type"] == "blocked"
    assert engine.step(tick(21), entry_score=0.7, minimum_score=0.6)[0]["type"] == "signal"
    cancelled = engine.step(tick(22, liquidity_usd=15_000))[0]
    assert cancelled["type"] == "cancelled"
    assert cancelled["reason"] == "liquidity_below_minimum"
    assert engine.open_positions == engine.pending_orders == 0


def test_fill_cost_scales_with_liquidity():
    costs = Costs(priority_fee_usd=0.2)
    thin_buy = quote_fill("buy", 1, 20_000, 500, costs)
    deep_buy = quote_fill("buy", 1, 200_000, 500, costs)
    sell = quote_fill("sell", 1, 20_000, thin_buy.quantity, costs)
    with_pool_fee = quote_fill("buy", 1, 20_000, 500, costs, pool_fee_pct=1)
    assert thin_buy.quantity < deep_buy.quantity < 500
    assert thin_buy.slippage_usd > deep_buy.slippage_usd > 0
    assert sell.settlement_usd < thin_buy.quantity < thin_buy.settlement_usd
    assert thin_buy.dex_fee_usd == 1.5
    assert with_pool_fee.dex_fee_usd == 5.0
    assert with_pool_fee.quantity < thin_buy.quantity


def test_slippage_stress_worsens_the_quote_without_changing_fees():
    costs = Costs()
    baseline = quote_fill("buy", 1, 55_000, 500, costs)
    stressed = quote_fill("buy", 1, 55_000, 500, costs, slippage_multiplier=2)
    assert stressed.quantity < baseline.quantity
    assert stressed.slippage_usd > baseline.slippage_usd
    assert stressed.dex_fee_usd == baseline.dex_fee_usd
    assert stressed.priority_fee_usd == baseline.priority_fee_usd


def test_delay_stress_skips_an_earlier_matching_quote(strategy):
    engine = Engine(strategy, extra_fill_delay_seconds=300)
    signal, = engine.step(tick(20))
    assert signal["fill_eligible_at"] == (T0 + timedelta(minutes=26)).isoformat()
    assert engine.step(tick(25, price=0.95)) == []
    fill, = engine.step(tick(26, price=1.2))
    assert fill["mid_price_usd"] == 1.2


def test_failed_sell_retries_and_state_round_trips(strategy, monkeypatch):
    engine = Engine(strategy)
    engine.step(tick(20))
    engine.step(tick(21))
    exit_signal = engine.step(tick(22, price=1.40))[0]
    assert exit_signal["reason"] == "take_profit"
    restored = Engine(strategy, engine.state_dict())
    assert restored.state_dict() == engine.state_dict()
    assert restored.equity_usd == engine.equity_usd

    monkeypatch.setattr(Engine, "_transaction_fails", lambda self, order, snapshot: order.attempts == 1)
    failure = restored.step(tick(23, price=1.45))[0]
    assert failure["type"] == "failed" and failure["will_retry"]
    assert restored.pending_orders == restored.open_positions == 1
    failed_fee = restored.config.costs.priority_fee_usd
    assert restored.positions["mint"].failed_exit_fees_usd == failed_fee
    fill, result = restored.step(tick(24, price=1.50))
    assert fill["type"] == "filled"
    assert result["entry_cost_usd"] == pytest.approx(strategy.position_size_usd + failed_fee * 2)
    assert result["pnl_usd"] == pytest.approx(restored.cash_usd - strategy.initial_cash_usd)
    assert restored.pending_orders == restored.open_positions == 0


def test_failed_buy_costs_priority_fee_and_never_opens(strategy):
    strategy = strategy.model_copy(update={"costs": Costs(failed_transaction_rate=1)})
    engine = Engine(strategy)
    engine.step(tick(20))
    failure = engine.step(tick(21))[0]
    assert failure["type"] == "failed" and not failure["will_retry"]
    assert engine.cash_usd == strategy.initial_cash_usd - strategy.costs.priority_fee_usd
    assert engine.costs.dex_fees_usd == 0
    assert engine.open_positions == 0


def test_zero_liquidity_rug_is_outcome_without_fake_fill(strategy):
    engine = Engine(strategy)
    engine.step(tick(20))
    engine.step(tick(21))
    engine.step(tick(22, status="rugged", liquidity_usd=0, honeypot="unknown"))
    [lost] = engine.step(tick(23, status="rugged", liquidity_usd=0, honeypot="unknown"))
    assert lost["type"] == "outcome"
    assert lost["reason"] == "confirmed_pool_loss"
    assert lost["return_pct"] == -100
    assert lost["pnl_usd"] == -strategy.position_size_usd - strategy.costs.priority_fee_usd
    assert engine.open_positions == 0


def test_missing_quote_is_unsettled_and_uses_conservative_mark(strategy):
    engine = Engine(strategy)
    engine.step(tick(20))
    engine.step(tick(21))
    engine.step(tick(400, mint="another", pool="other"))
    assert engine.open_positions == 1
    assert engine.equity_usd == engine.cash_usd
    signal = engine.step(tick(401, price=None, liquidity_usd=None, status="unknown", honeypot="unknown"))[0]
    assert signal["reason"] == "max_hold"
    events = engine.step(tick(402, price=None, liquidity_usd=None, status="unknown"))
    assert [event["reason"] for event in events] == ["exit_route_unavailable"]
    assert engine.open_positions == 1


def test_reports_keep_two_equity_curves_and_remove_winning_trade(strategy):
    rows = [tick(20), tick(21), tick(22, price=1.4), tick(23, price=1.4)]
    report = run_backtest(strategy, rows)
    assert report["metrics"]["trade_count"] == 1
    assert report["metrics"]["confidence_warning"]
    assert report["metrics"]["total_return_pct"] > 0
    assert report["without_top_3"]["trade_count"] == 0
    assert report["without_top_3"]["total_return_pct"] == pytest.approx(0)
    assert all(
        point["equity_usd"] == pytest.approx(strategy.initial_cash_usd)
        for point in report["equity_curve_without_top_3"]
    )
    assert report["excluded_top_trades"] == report["trades"]


def test_configuration_versions_and_failures_are_reproducible(strategy):
    original = strategy.model_copy(update={"costs": Costs(failed_transaction_rate=0.5)})
    renamed = original.model_copy(update={"name": "Separate paper lane"})
    assert original.version != renamed.version
    first = Engine(original)
    second = Engine(renamed)
    first.step(tick(20))
    second.step(tick(20))
    assert first.step(tick(21))[0]["type"] == second.step(tick(21))[0]["type"]


def test_rehydration_preserves_the_quote_pruning_clock(strategy):
    strategy = strategy.model_copy(update={"costs": Costs(stale_mark_minutes=1)})
    engine = Engine(strategy)
    engine.step(tick(20), warmup=True)
    for minute in (49.5, 50, 50.5):
        engine = Engine(strategy, engine.state_dict())
        engine.step(tick(minute, mint="new", pool="new"), warmup=True)
    assert ("mint", "pool") not in engine.latest
