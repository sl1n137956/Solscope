import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from app import backtests
from app.db import Database
from app.fixtures import DEMO_AS_OF, demo_snapshots
from app.strategies import load_strategies


@pytest.fixture
def isolated_database():
    url = os.getenv('TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set TEST_DATABASE_URL to run Postgres integration tests.')
    schema = f'test_{uuid4().hex}'
    with psycopg.connect(url, autocommit=True) as connection:
        connection.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
        try:
            db = Database(make_conninfo(url, options=f'-c search_path={schema}'))
            db.initialize()
            backtests.initialize(db)
            yield db
        finally:
            connection.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))


def test_chronological_split_and_atomic_one_use_holdout(isolated_database, monkeypatch):
    db = isolated_database
    assert backtests.get_split(db, 'demo') is None
    db.store_snapshots(demo_snapshots())
    strategy = next(iter(load_strategies().values()))
    report = backtests.run_segment(db, 'demo', strategy, 'validation')
    dates = backtests.get_split(db, 'demo')
    assert report['window']['start'] == dates['validation_start']
    assert report['window']['end'] == dates['test_start']
    assert datetime.fromisoformat(dates['end_at']) < DEMO_AS_OF
    assert backtests.run_segment(db, 'demo', strategy, 'validation')['id'] == report['id']
    assert all(row['segment'] != 'test' for row in backtests.list_results(db, 'demo'))
    stress = backtests.stress_result(db, 'demo', report['id'])
    cases = {row['id']: row for row in stress['scenarios']}
    assert stress['mode'] == 'demo' and stress['segment'] == 'validation'
    assert stress['stressed_fill_delay_seconds'] > stress['baseline_fill_delay_seconds']
    assert cases['baseline']['metrics'] == report['report']['metrics']
    assert cases['without-top-three']['metrics'] == report['report']['without_top_3']
    assert cases['longer-delay']['equity_curve'] != cases['baseline']['equity_curve']
    assert cases['higher-slippage']['equity_curve'] != cases['baseline']['equity_curve']
    assert [row['id'] for row in backtests.list_results(db, 'demo')] == [report['id']]

    def use_test():
        try:
            return backtests.run_segment(db, 'demo', strategy, 'test')
        except backtests.TestAlreadyUsed:
            return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: use_test(), range(2)))
    saved, = (item for item in results if item is not None)
    assert saved['window']['start'] == dates['test_start']
    assert saved['window']['end'] == dates['end_at']
    assert backtests.get_result(db, 'demo', saved['id'])['report']['metrics']

    def unexpected_history_read(**_):
        pytest.fail('Stress tests must stop before reading held-out observations.')

    monkeypatch.setattr(db, 'snapshots', unexpected_history_read)
    with pytest.raises(backtests.StressUnavailable, match='train and validation'):
        backtests.stress_result(db, 'demo', saved['id'])
