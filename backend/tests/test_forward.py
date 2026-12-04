from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
import os
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.sql import Identifier, SQL
import pytest

from app.db import Database
from app.execution import run_backtest
from app.fixtures import DEMO_AS_OF
from app.forward import ForwardTester
from app.strategies import load_strategies
from app.tokens import Snapshot

START = DEMO_AS_OF - timedelta(hours=12)


@pytest.fixture
def database():
    url = os.getenv('TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set TEST_DATABASE_URL to run forward Postgres integration tests')
    schema = f'test_forward_{uuid4().hex}'
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(SQL('CREATE SCHEMA {}').format(Identifier(schema)))
        try:
            db = Database(make_conninfo(url, options=f'-csearch_path={schema}'))
            db.initialize()
            yield db
        finally:
            admin.execute(SQL('DROP SCHEMA {} CASCADE').format(Identifier(schema)))


def observations(mint, at, exit_price):
    return [
        Snapshot(
            source='demo', mint=mint, pool=f'{mint}-pool', name=mint, symbol=mint.upper(),
            observed_at=at + timedelta(minutes=minute),
            recorded_at=at + timedelta(minutes=minute),
            first_pool_at=at - timedelta(minutes=20),
            price_usd=price, liquidity_usd=50_000, volume_1h_usd=26_000,
            price_change_5m_pct=change, holder_count=200, top_holder_pct=12,
            mint_authority_revoked=True, freeze_authority_revoked=True,
            honeypot='pass', status='active',
        )
        for minute, price, change in ((0, 1.00, 12), (1, 1.04, 6), (2, exit_price, 0), (3, exit_price, 0))
    ]


def test_forward_matches_backtest_and_restarts_without_repeating_fills(database):
    strategy = load_strategies()['launch-momentum']
    strategy = strategy.model_copy(update={
        'costs': strategy.costs.model_copy(update={'failed_transaction_rate': 0.0}),
    })
    rows = observations('winner', START + timedelta(seconds=1), 1.50) + observations('loser', START + timedelta(minutes=5), 0.70)
    assert database.store_snapshots(rows[:2]) == 2

    tester = ForwardTester(database, 'demo')
    tester.initialize()
    tester.ensure_lane('restart', strategy, START, kind='strategy')
    assert tester.process_available() > 0
    assert tester.lane_report('restart')['open_positions'] == 1

    assert database.store_snapshots(rows) == 6
    assert database.store_snapshots(rows) == 0
    restarted = ForwardTester(database, 'demo')
    assert restarted.process_available() > 0
    assert restarted.process_available() == 0

    snapshots = database.snapshots(start=START, source='demo')
    research = run_backtest(strategy, snapshots)
    forward = restarted.lane_report('restart')
    assert research['metrics']['trade_count'] == 2
    assert forward['metrics'] == pytest.approx(research['metrics'])
    assert forward['open_positions'] == research['open_positions'] == 0
    assert forward['pending_orders'] == research['pending_orders'] == 0
    logged_outcomes = restarted.trade_log(event_type='outcome')['events']
    assert len(logged_outcomes) == 2
    assert sorted(event['snapshot_id'] for event in logged_outcomes) == sorted(
        event['snapshot_id'] for event in research['trades']
    )
    assert restarted.trade_log(event_type='signal')['total'] == 4
    assert restarted.trade_log(event_type='filled')['total'] == 4


def test_model_lane_requires_scorer_and_observes_its_own_start(database):
    strategy = load_strategies()['launch-momentum']
    strategy = strategy.model_copy(update={
        'costs': strategy.costs.model_copy(update={'failed_transaction_rate': 0.0}),
    })
    before = observations('before-start', START - timedelta(minutes=10), 1.50)
    after = observations('after-start', START + timedelta(minutes=1), 1.50)
    end = START + timedelta(minutes=5)
    at_end = observations('at-end', end, 1.50)
    database.store_snapshots([*before, *after, *at_end])

    tester = ForwardTester(database, 'demo')
    tester.initialize()
    tester.ensure_lane('challenger', strategy, START, model_version='model-a', minimum_score=0.6, end_at=end)
    assert tester.process_available() == 0
    assert tester.trade_log()['total'] == 0

    assert tester.process_available(scorers={'model-a': lambda *_: 0.9}) == 4
    assert tester.process_available(scorers={'model-a': lambda *_: 0.9}) == 0
    logged = tester.trade_log(event_type='outcome')['events']
    assert [event['mint'] for event in logged] == ['after-start']
    assert tester.lane_report('challenger')['metrics']['trade_count'] == 1


def test_calendar_reports_per_lane_realized_results_and_data_coverage(database):
    february = datetime(2027, 2, 1, tzinfo=UTC)
    start = february + timedelta(days=1, hours=9)
    end = february + timedelta(days=6)
    winning_day = start + timedelta(hours=1)
    gap_day = winning_day + timedelta(days=1)
    quiet_day = winning_day + timedelta(days=2)
    losing_day = winning_day + timedelta(days=3)
    unpriced_day = losing_day + timedelta(days=1)

    strategy = load_strategies()['launch-momentum']
    strategy = strategy.model_copy(update={
        'costs': strategy.costs.model_copy(update={'failed_transaction_rate': 0.0}),
    })
    always_fail = strategy.model_copy(update={
        'costs': strategy.costs.model_copy(update={'failed_transaction_rate': 1.0}),
    })
    late_observation = replace(
        observations('quiet', gap_day, 1.00)[0],
        recorded_at=quiet_day,
        price_change_5m_pct=0.0,
    )
    unpriced_observation = replace(
        observations('unpriced', unpriced_day, 1.0)[0],
        price_usd=None, liquidity_usd=None, price_change_5m_pct=0.0, status='unknown',
    )
    database.store_snapshots([
        *observations('winner', winning_day, 1.50),
        late_observation,
        *observations('loser', losing_day, 0.70),
        unpriced_observation,
        *observations('out-of-window', end, 1.50),
    ])

    tester = ForwardTester(database, 'demo')
    tester.initialize()
    tester.ensure_lane('calendar', strategy, start, kind='strategy', end_at=end)
    tester.ensure_lane('failing', always_fail, start, kind='strategy', end_at=end)
    assert tester.process_available() > 0
    assert tester.calendar('unknown', february.date()) is None
    result = tester.calendar('calendar', february.date())
    assert result['mode'] == 'demo'
    assert result['month'] == '2027-02'
    assert len(result['days']) == 28
    days = {entry['date']: entry for entry in result['days']}

    winner = days[winning_day.date().isoformat()]
    assert winner['status'] == 'traded'
    assert winner['snapshots'] == winner['priced_snapshots'] == 4
    assert winner['signals'] == winner['fills'] == 2
    assert winner['settled_trades'] == winner['winners'] == 1
    assert winner['losers'] == 0
    assert winner['first_seen_at'] == winning_day
    assert winner['last_seen_at'] == winning_day + timedelta(minutes=3)
    log = tester.trade_log(run_id='calendar', day=winning_day.date())
    assert log['total'] == winner['events'] == 5
    assert all(event['run_id'] == 'calendar' and event['mint'] == 'winner' for event in log['events'])
    fills = [event for event in log['events'] if event['type'] == 'filled']
    outcome = next(event for event in log['events'] if event['type'] == 'outcome')
    buy = next(event for event in fills if event['side'] == 'buy')
    sell = next(event for event in fills if event['side'] == 'sell')
    assert buy['signal_price_usd'] == pytest.approx(1)
    assert buy['execution_price_usd'] > buy['signal_price_usd']
    assert buy['observed_at'] == winning_day + timedelta(minutes=1)
    assert datetime.fromisoformat(buy['signal_at']) == winning_day
    assert winner['net_realized_usd'] == pytest.approx(outcome['pnl_usd'])
    assert winner['net_realized_usd'] > 0
    assert winner['gross_attributed_trades'] == 1
    assert winner['gross_settled_usd'] == pytest.approx((sell['mid_price_usd'] - buy['mid_price_usd']) * buy['quantity'])
    for total, per_fill in [
        ('dex_fees_usd', 'dex_fee_usd'),
        ('priority_fees_usd', 'priority_fee_usd'),
        ('slippage_usd', 'slippage_usd'),
    ]:
        assert winner[total] == pytest.approx(sum(fill[per_fill] for fill in fills))
    assert winner['gross_settled_usd'] == pytest.approx(winner['net_realized_usd'] + sum(
        winner[key] for key in ('dex_fees_usd', 'priority_fees_usd', 'slippage_usd')
    ))

    gap = days[gap_day.date().isoformat()]
    assert gap['status'] == 'missing'
    assert gap['snapshots'] == 0
    assert gap['net_realized_usd'] is None
    quiet = days[quiet_day.date().isoformat()]
    assert quiet['status'] == 'no_trades'
    assert quiet['snapshots'] == 1
    assert quiet['net_realized_usd'] == 0
    assert quiet['first_seen_at'] == quiet_day
    loser = days[losing_day.date().isoformat()]
    assert loser['status'] == 'traded'
    assert loser['settled_trades'] == loser['losers'] == 1
    assert loser['net_realized_usd'] < 0
    unpriced = days[unpriced_day.date().isoformat()]
    assert unpriced['status'] == 'missing'
    assert unpriced['snapshots'] == 1 and unpriced['priced_snapshots'] == 0
    assert unpriced['net_realized_usd'] is None
    for outside in (february.date(), end.date(), date(2027, 2, 28)):
        assert days[outside.isoformat()]['status'] == 'outside_run'

    failed = tester.calendar('failing', february.date())['days'][1]
    assert failed['failures'] == 1
    assert failed['settled_trades'] == 0
    assert failed['dex_fees_usd'] == failed['slippage_usd'] == 0
    assert failed['priority_fees_usd'] == failed['failed_entry_fees_usd'] == always_fail.costs.priority_fee_usd
    assert failed['net_realized_usd'] == -always_fail.costs.priority_fee_usd


def test_calendar_preserves_positions_open_at_the_end_of_a_day(database):
    entry_at = datetime(2027, 2, 2, 23, 58, tzinfo=UTC)
    rows = observations('overnight', entry_at, 1.5)
    database.store_snapshots(rows)
    strategy = load_strategies()['launch-momentum']
    strategy = strategy.model_copy(update={
        'costs': strategy.costs.model_copy(update={'failed_transaction_rate': 0.0}),
    })
    tester = ForwardTester(database, 'demo')
    tester.initialize()
    tester.ensure_lane('overnight', strategy, entry_at - timedelta(minutes=1), kind='strategy')
    assert tester.process_available() == 4
    first_day, second_day = tester.calendar('overnight', entry_at.date())['days'][1:3]
    assert first_day['settled_trades'] == 0
    assert len(first_day['open_positions']) == 1
    position = first_day['open_positions'][0]
    assert position['symbol'] == 'OVERNIGHT'
    assert position['opened_at'] == entry_at + timedelta(minutes=1)
    assert position['entry_cost_usd'] == pytest.approx(strategy.position_size_usd + strategy.costs.priority_fee_usd)
    assert second_day['settled_trades'] == 1
    assert second_day['open_positions'] == []
