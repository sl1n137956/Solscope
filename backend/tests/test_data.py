from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.sql import Identifier, SQL
import pytest

from app.collector import SPL_2022, _markets_by_mint, _snapshot
from app.db import Database, SNAPSHOT_STREAM
from app.tokens import Snapshot

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)
MINT = 'Fb2dqkmJCKh7ypPTXEeYPeUnrV32oLc7y3ExKBJpump'
POOL = '4grRue18APhVJYhJMZsmwpz2ndsBQj1JaN6aumxxfeVz'
OTHER_POOL = 'E6RbuozUjZshXH3sRKgCaoXPzfc7EMFiyu4HRxf6ERrH'
TOKEN = {'name': 'Example', 'symbol': 'EX', 'usdPrice': 5, 'holderCount': 456,
         'audit': {'topHoldersPercentage': 12}}


def market(pool=POOL, *, price='0.002', liquidity='10000', sellers=2):
    return {
        'attributes': {'address': pool, 'base_token_price_usd': price,
                       'reserve_in_usd': liquidity, 'transactions': {'m5': {'sells': 3, 'sellers': sellers}}},
        'relationships': {'base_token': {'data': {'id': f'solana_{MINT}'}}},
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
    assert _markets_by_mint([alternate], {MINT: gone}) == {}
    assert _markets_by_mint([alternate, market()], {MINT: gone})[MINT]['attributes']['address'] == POOL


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


class FakeRedis:
    def __init__(self):
        self.records = []
        self.fail = True

    def pipeline(self, *, transaction):
        assert transaction
        return self

    def __enter__(self):
        self.pending = []
        return self

    def __exit__(self, *args):
        pass

    def xadd(self, stream, fields):
        assert stream == SNAPSHOT_STREAM
        self.pending.append(fields)

    def execute(self):
        if self.fail:
            raise RuntimeError('Redis unavailable')
        self.records.extend(self.pending)


def test_outbox_retries_and_records_when_live_event_became_available(database):
    old = datetime.now(timezone.utc) - timedelta(days=1)
    live = Snapshot(mint=MINT, name='Example', symbol='EX', pool=POOL, first_pool_at=old,
                    observed_at=old, recorded_at=old)
    assert database.store_snapshots([live]) == 1
    loaded = database.latest_tokens('live')[0]
    assert loaded.recorded_at > old
    assert database.snapshots(end=old + timedelta(seconds=1), source='live') == []
    broker = FakeRedis()
    with pytest.raises(RuntimeError, match='Redis unavailable'):
        database.publish_outbox(broker)
    broker.fail = False
    assert database.publish_outbox(broker) == 1
    assert database.publish_outbox(broker) == 0
    assert broker.records == [{'snapshot_id': loaded.id, 'source': 'live', 'mint': MINT}]
