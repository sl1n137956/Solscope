from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
import threading
import time
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.sql import Identifier, SQL
import pytest

from app.collector import SPL_2022, _markets_by_mint, _snapshot
from app.db import Database
from app.execution import run_backtest
from app.forward import ForwardTester
from app.strategies import Costs, load_strategies
from app.tokens import Snapshot

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)
MINT = 'Fb2dqkmJCKh7ypPTXEeYPeUnrV32oLc7y3ExKBJpump'
POOL = '4grRue18APhVJYhJMZsmwpz2ndsBQj1JaN6aumxxfeVz'
OTHER_POOL = 'E6RbuozUjZshXH3sRKgCaoXPzfc7EMFiyu4HRxf6ERrH'
TOKEN = {'name': 'Example', 'symbol': 'EX', 'usdPrice': 5, 'holderCount': 456,
         'audit': {'topHoldersPercentage': 12}}


def market(pool=POOL, *, price='0.002', liquidity='10000', sellers=2, change='6', created_at=None):
    attributes = {
        'address': pool, 'base_token_price_usd': price, 'reserve_in_usd': liquidity,
        'transactions': {'m5': {'sells': 3 if sellers else 0, 'sellers': sellers}},
        'price_change_percentage': {'m5': change},
    }
    if created_at is not None:
        attributes['pool_created_at'] = created_at
    return {
        'attributes': attributes,
        'relationships': {
            'base_token': {'data': {'id': f'solana_{MINT}'}},
            'dex': {'data': {'id': 'raydium'}},
        },
    }


def mint_account(extension='metadataPointer'):
    info = {'isInitialized': True, 'mintAuthority': None, 'freezeAuthority': None,
            'extensions': [{'extension': extension}]}
    return {'owner': SPL_2022, 'data': {'parsed': {'type': 'mint', 'info': info}}}


def test_sell_check_requires_rpc_and_a_tradeable_market():
    good = _snapshot(MINT, NOW, TOKEN, {}, market(), mint_account(), None)
    assert good.status == 'active'
    assert good.honeypot == 'pass'
    assert good.mint_authority_revoked is True
    assert good.freeze_authority_revoked is True
    assert good.top_holder_pct == 12
    assert good.holder_count == 456
    assert _snapshot(MINT, NOW, TOKEN, {}, market(sellers=1), mint_account(), None).honeypot == 'unknown'
    assert _snapshot(MINT, NOW, TOKEN, {}, market(), {}, None).honeypot == 'unknown'
    assert _snapshot(MINT, NOW, TOKEN, {}, market(), mint_account('transferHook'), None).honeypot == 'fail'
    assert _snapshot(MINT, NOW, TOKEN, {}, market(price=None), mint_account(), None).price_usd is None


def test_missing_pinned_pool_has_no_fabricated_price_and_stays_pinned():
    prior = _snapshot(MINT, NOW, TOKEN, {}, market(), mint_account(), None)
    alternate = market(OTHER_POOL, liquidity='50000')
    assert _markets_by_mint([alternate], {MINT: prior}) == {}
    gone = _snapshot(MINT, NOW + timedelta(minutes=1), TOKEN, {}, {}, mint_account(), prior)
    assert gone.pool == POOL
    assert gone.status == 'unknown'
    assert gone.honeypot == 'unknown'
    assert gone.price_usd is None
    assert gone.liquidity_usd is None
    assert gone.provenance['status_basis'] == 'reserves_not_observed'
    assert _markets_by_mint([alternate], {MINT: gone}) == {}
    assert _markets_by_mint([alternate, market()], {MINT: gone})[MINT]['attributes']['address'] == POOL


def _priced(at, liquidity, price, previous, *, sellers=3):
    created = (NOW - timedelta(minutes=40)).isoformat()
    return _snapshot(
        MINT, at, TOKEN, {}, market(price=price, liquidity=liquidity, sellers=sellers, created_at=created),
        mint_account(), previous,
    )


def test_live_zero_reserves_are_rugged_only_after_observed_liquidity():
    """Quiet and merely empty pools stay out of the confirmed-rug path."""
    prior = _priced(NOW, '80000', '1', None)
    assert prior.status == 'active'
    quiet = _priced(NOW + timedelta(minutes=1), '25000', '1', prior, sellers=0)
    assert quiet.status == 'active'
    assert quiet.provenance['status_basis'] == 'positive_reserves'
    empty = _priced(NOW, '0', '0', None)
    assert empty.status == 'inactive'
    assert empty.provenance['status_basis'] == 'zero_reserves_without_prior_liquidity'
    drained = _priced(NOW + timedelta(minutes=1), '0', '0', prior)
    assert drained.status == 'rugged'
    assert drained.liquidity_usd == 0
    assert drained.provenance['status_basis'] == 'drained_after_positive_reserves'
    assert drained.provenance['prior_positive_liquidity_usd'] == prior.liquidity_usd
    # A missed poll in between does not erase the reserve we already saw.
    gap = _snapshot(MINT, NOW + timedelta(minutes=1), TOKEN, {}, {}, mint_account(), prior)
    assert gap.status == 'unknown'
    after_gap = _priced(NOW + timedelta(minutes=2), '0', '0', gap)
    assert after_gap.status == 'rugged'
    other_pool = _snapshot(
        MINT, NOW + timedelta(minutes=1), TOKEN, {}, market(OTHER_POOL, price='0', liquidity='0'),
        mint_account(), prior,
    )
    assert other_pool.pool == OTHER_POOL
    assert other_pool.status == 'inactive'


def test_drained_live_observation_settles_in_backtest_without_a_fake_fill():
    first = _priced(NOW, '80000', '1', None)
    second = _priced(NOW + timedelta(seconds=70), '80000', '1.05', first)
    third = _priced(NOW + timedelta(seconds=140), '0', '0', second)
    fourth = _priced(NOW + timedelta(seconds=210), '0', '0', third)
    assert [row.status for row in (first, second, third, fourth)] == ['active', 'active', 'rugged', 'rugged']
    strategy = load_strategies()['launch-momentum'].model_copy(update={'costs': Costs(failed_transaction_rate=0)})
    report = run_backtest(strategy, [first, second, third, fourth])
    assert report['open_positions'] == 0
    assert [trade['reason'] for trade in report['trades']] == ['confirmed_pool_loss']
    # An empty pool we never saw funded is not a confirmed rug, so the position stays open.
    inactive = _priced(NOW + timedelta(seconds=280), '0', '0', None)
    assert inactive.status == 'inactive'
    held = run_backtest(strategy, [first, second, inactive])
    assert held['open_positions'] == 1
    assert held['trades'] == []


@pytest.fixture
def database():
    url = os.getenv('TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set TEST_DATABASE_URL to enable Postgres data tests')
    schema = f'test_data_{uuid4().hex}'
    with psycopg.connect(url, autocommit=True) as connection:
        connection.execute(SQL('CREATE SCHEMA {}').format(Identifier(schema)))
        try:
            isolated = Database(make_conninfo(url, options=f'-csearch_path={schema}'))
            isolated.initialize()
            yield isolated
        finally:
            connection.execute(SQL('DROP SCHEMA {} CASCADE').format(Identifier(schema)))


def test_snapshot_availability_and_dead_token_retention(database):
    initial = Snapshot(source='demo', mint=MINT, name='Example', symbol='EX', pool=POOL,
                       first_pool_at=NOW - timedelta(minutes=1), observed_at=NOW,
                       recorded_at=NOW + timedelta(minutes=1), status='active')
    gone = replace(initial, observed_at=NOW + timedelta(minutes=2), recorded_at=NOW + timedelta(minutes=3),
                   status='rugged', price_usd=0, liquidity_usd=0)
    assert database.store_snapshots([gone, initial]) == 2
    assert database.store_snapshots([gone, initial]) == 0
    assert database.snapshots(end=NOW + timedelta(minutes=1), source='demo') == []
    assert [row.status for row in database.snapshots(end=NOW + timedelta(minutes=2), source='demo')] == ['active']
    assert [row.status for row in database.snapshots(source='demo')] == ['active', 'rugged']
    assert database.latest_tokens('demo')[0].status == 'rugged'
    with database.connect() as connection:
        assert connection.execute('SELECT count(*) AS count FROM tokens').fetchone()['count'] == 1
        assert connection.execute('SELECT count(*) AS count FROM token_pools').fetchone()['count'] == 1


def _pending(database) -> int:
    with database.connect() as connection:
        return connection.execute(
            'SELECT count(*) AS n FROM snapshot_outbox WHERE published_at IS NULL',
        ).fetchone()['n']


def _events(database) -> int:
    with database.connect() as connection:
        return connection.execute('SELECT count(*) AS n FROM forward_events').fetchone()['n']


def test_live_rug_is_retained_and_forward_matches_backtest(database):
    first = _priced(NOW, '80000', '1', None)
    second = _priced(NOW + timedelta(seconds=70), '80000', '1.05', first)
    third = _priced(NOW + timedelta(seconds=140), '0', '0', second)
    fourth = _priced(NOW + timedelta(seconds=210), '0', '0', third)
    rows = [replace(row, source='demo', recorded_at=row.observed_at) for row in (first, second, third, fourth)]
    assert database.store_snapshots(rows) == 4
    stored = database.snapshots(source='demo')
    assert [row.status for row in stored] == ['active', 'active', 'rugged', 'rugged']
    strategy = load_strategies()['launch-momentum'].model_copy(update={'costs': Costs(failed_transaction_rate=0)})
    research = run_backtest(strategy, stored)
    paper = ForwardTester(database, 'demo')
    paper.initialize()
    paper.ensure_lane('rug', strategy, stored[0].available_at - timedelta(seconds=1), kind='strategy')
    assert paper.process_available() == 4
    assert paper.process_available() == 0
    forward = paper.lane_report('rug')
    assert research['open_positions'] == forward['open_positions'] == 0
    assert research['trades'][0]['reason'] == 'confirmed_pool_loss'
    assert paper.trade_log(event_type='outcome')['events'][0]['reason'] == 'confirmed_pool_loss'
    # Historical rows are not rewritten when a later observation is classified.
    assert stored[0].status == 'active'


def test_preexisting_inactive_zero_uses_only_earlier_liquidity(database):
    start = NOW - timedelta(minutes=30)
    funded = Snapshot(
        source='live', mint=MINT, name='Example', symbol='EX', pool=POOL, first_pool_at=start,
        observed_at=start, price_usd=1, liquidity_usd=50_000, status='active',
    )
    stale = replace(funded, observed_at=start + timedelta(minutes=5), price_usd=0, liquidity_usd=0, status='inactive',
                    provenance={})
    assert database.store_snapshots([funded, stale]) == 2
    assert database.latest_tokens('live')[0].status == 'inactive'
    prior = database.last_positive_liquidity('live', MINT, POOL)
    assert prior == 50_000
    recovered = _priced(start + timedelta(minutes=6), '0', '0', database.latest_tokens('live')[0])
    assert recovered.status == 'inactive'
    recovered = _snapshot(
        MINT, start + timedelta(minutes=6), TOKEN, {}, market(price='0', liquidity='0'), mint_account(),
        database.latest_tokens('live')[0], prior_positive_liquidity=prior,
    )
    assert recovered.status == 'rugged'
    assert database.store_snapshots([replace(recovered, source='live')]) == 1
    assert [row.status for row in database.snapshots(source='live')] == ['active', 'inactive', 'rugged']
    assert database.latest_tokens('live')[0].status == 'rugged'


def test_postgres_outbox_advances_once_and_catches_up(database, monkeypatch):
    old = datetime.now(timezone.utc) - timedelta(days=1)
    live = Snapshot(mint=MINT, name='Example', symbol='EX', pool=POOL, first_pool_at=old, observed_at=old)
    assert database.store_snapshots([live]) == 1
    loaded = database.latest_tokens('live')[0]
    assert loaded.recorded_at > old
    assert database.snapshots(end=old + timedelta(seconds=1), source='live') == []
    assert _pending(database) == 1
    strategy = load_strategies()['launch-momentum'].model_copy(update={'costs': Costs(failed_transaction_rate=0)})
    paper = ForwardTester(database, 'live')
    paper.initialize()
    paper.ensure_lane('catch-up', strategy, old - timedelta(minutes=1), kind='strategy')

    def boom(*_args, **_kwargs):
        raise RuntimeError('advance failed')

    original = paper._advance_lane
    monkeypatch.setattr(paper, '_advance_lane', boom)
    with pytest.raises(RuntimeError, match='advance failed'):
        paper.process_available()
    assert _pending(database) == 1
    monkeypatch.setattr(paper, '_advance_lane', original)
    assert paper.process_available() == 1
    assert paper.process_available() == 0
    assert _pending(database) == 0
    settled = _events(database)
    assert database.store_snapshots([live]) == 0
    assert paper.process_available() == 0
    assert _events(database) == settled

    later = replace(live, observed_at=datetime.now(timezone.utc))
    extra = replace(later, mint='ExtraMint11111111111111111111111111111111', pool=OTHER_POOL)
    assert database.store_snapshots([later, extra]) == 2
    assert _pending(database) == 2
    assert paper.process_available() == 2
    assert paper.process_available() == 0
    assert _pending(database) == 0
    assert _events(database) >= settled


def test_snapshot_notify_wakes_without_waiting_for_the_poll(database):
    listener = database.snapshot_listener()
    listener.connect()
    times = {}

    def insert():
        time.sleep(0.2)
        times['before'] = time.perf_counter()
        at = datetime.now(timezone.utc)
        database.store_snapshots([
            Snapshot(mint=MINT, name='Example', symbol='EX', pool=POOL, first_pool_at=at, observed_at=at),
        ])
        times['after'] = time.perf_counter()

    thread = threading.Thread(target=insert)
    thread.start()
    try:
        woke = time.perf_counter()
        hit = listener.wait(3)
        woke = time.perf_counter()
    finally:
        thread.join()
        listener.close()
    latency = woke - times['before']
    print(f'NOTIFY wake upper bound {latency:.4f}s (insert window {times["after"] - times["before"]:.4f}s)')
    assert hit is True
    assert latency < 1
