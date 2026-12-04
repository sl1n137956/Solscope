import os
from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from app import backtests
from app.db import Database
from app.fixtures import DEMO_AS_OF, demo_snapshots
from app.forward import ForwardTester
from app.model import ModelError, ModelRegistry, failure_backoff, schedule_is_due
from app.strategies import load_strategies


@pytest.fixture
def model_database():
    url = os.getenv('TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set TEST_DATABASE_URL to exercise model integration with Postgres.')
    schema = f'test_model_{uuid4().hex}'
    with psycopg.connect(url, autocommit=True) as connection:
        connection.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
        try:
            db = Database(make_conninfo(url, options=f'-c search_path={schema}'))
            db.initialize()
            backtests.initialize(db)
            yield db
        finally:
            connection.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))


def _registry(db, source='demo'):
    forward = ForwardTester(db, source)
    forward.initialize()
    registry = ModelRegistry(db, source, forward, challenger_days=1, min_forward_trades=2)
    registry.initialize()
    return registry


def test_walk_forward_records_reproducible_lineage_and_excludes_strategy_holdout(model_database):
    db = model_database
    registry = _registry(db)
    db.store_snapshots(demo_snapshots())
    result = registry.train()
    assert registry.status()['champion_id'] is None
    assert registry.champion_scores([]) == {}
    assert len(result['walk_forward']) == 3
    assert result['out_of_sample']['auc'] is not None
    assert 0 <= result['out_of_sample']['auc'] <= 1
    dataset = registry.dataset(result['id'])
    assert len(dataset['dataset']['sha256']) == 64
    record = dataset['lineage']
    reserved = record['strategy_untouched_test']
    seen = {row.id: row.available_at.isoformat() for row in db.snapshots(source='demo')}
    assert all(seen[value] < reserved['start_at'] for row in record['labels'] for value in row[:3])
    closes_by_id = {row[0]: seen[row[2]] for row in record['labels']}
    for fold in record['folds']:
        assert max(closes_by_id[key] for key in fold['train_signal_ids']) < fold['start_at']
        assert max(closes_by_id[key] for key in fold['validation_signal_ids']) < fold['end_at']
    with pytest.raises(ModelError):
        registry.approve(result['id'])
    with pytest.raises(ModelError, match='fresh model holdout'):
        registry.train()


def _add_candidate(registry, version_id, baseline=None):
    strategy = load_strategies()['launch-momentum']
    policy = {'config': strategy.model_dump(mode='json')}
    comparison = {'passed': True, 'challenger': {'average_trade_usd': 25.0}}
    with registry.db.connect() as connection:
        connection.execute(
            '''INSERT INTO model_versions
               (id, source, baseline_id, artifact, dataset, lineage, walk_forward, out_of_sample, policy, threshold)
               VALUES (%s, %s, %s, '', '{}', '{}', '[]', %s, %s, 0.55)''',
            (version_id, registry.mode, baseline, Jsonb(comparison), Jsonb(policy)),
        )
        registry._start_next_trial(connection, baseline)


def test_paper_gate_approval_and_rollback_are_explicit_and_comparator_specific(model_database, monkeypatch):
    registry = _registry(model_database)
    now = DEMO_AS_OF
    latest_id = None
    trade_count = 1

    def clock(connection):
        return now

    def report(run_id, *, connection=None):
        return {'last_snapshot_id': latest_id if run_id.endswith('challenger') else None,
                'metrics': {'trade_count': trade_count, 'total_return_pct': 3 if run_id.endswith('challenger') else 1}}

    monkeypatch.setattr(registry, '_clock', clock)
    monkeypatch.setattr(registry.forward, 'lane_report', report)
    _add_candidate(registry, 'candidate-first')
    assert registry.status()['versions'][0]['forward']['remaining_seconds'] == 12 * 60 * 60
    with pytest.raises(ModelError, match='still in progress'):
        registry.approve('candidate-first')
    now += timedelta(days=2)
    with pytest.raises(ModelError, match='more settled trades'):
        registry.approve('candidate-first')
    trade_count = 2
    latest_id = 1
    with pytest.raises(ModelError, match='same observation window'):
        registry.approve('candidate-first')
    latest_id = None
    registry.detect_drift()
    state = registry.status()
    assert state['champion_id'] is None and state['versions'][0]['can_approve']
    release = registry.approve('candidate-first')
    assert release['action'] == 'approve'
    assert registry.status()['champion_id'] == 'candidate-first'
    with pytest.raises(ModelError, match='previously approved'):
        registry.rollback()
    _add_candidate(registry, 'candidate-stale')
    registry.detect_drift()
    _add_candidate(registry, 'candidate-second', baseline='candidate-first')
    registry.approve('candidate-second')
    with pytest.raises(ModelError, match='incumbent changed'):
        registry.approve('candidate-stale')
    state = registry.status()
    assert state['rollback_id'] == 'candidate-first'
    rolled = registry.rollback()
    assert rolled['action'] == 'rollback'
    assert registry.status()['champion_id'] == 'candidate-first'


def test_live_performance_drift_persists_once_per_deployment(model_database, monkeypatch):
    registry = _registry(model_database, 'live')
    now = DEMO_AS_OF
    returns = [10] * 19

    def report(run_id, *, connection=None):
        return {'last_snapshot_id': None,
                'metrics': {'trade_count': 2, 'total_return_pct': 3 if run_id.endswith('challenger') else 1},
                'recent_outcomes': [{'pnl_usd': value} for value in returns]}

    monkeypatch.setattr(registry, '_clock', lambda connection: now)
    monkeypatch.setattr(registry.forward, 'lane_report', report)
    _add_candidate(registry, 'live-candidate')
    now += timedelta(days=2)
    registry.approve('live-candidate')
    assert registry.detect_drift() is None
    returns.append(10)
    alert = registry.detect_drift()
    assert alert['expected_average_trade_usd'] == 25
    assert alert['observed_average_trade_usd'] == 10
    assert alert['confidence_warning']
    assert registry.detect_drift() is None
    assert len(registry.status()['alerts']) == 1


def test_failure_backoff_retries_before_the_success_interval():
    day = timedelta(hours=24)
    assert failure_backoff(1, day) == timedelta(minutes=15)
    assert failure_backoff(2, day) == timedelta(minutes=30)
    assert failure_backoff(3, day) == timedelta(hours=1)
    assert failure_backoff(20, day) == day
    now = DEMO_AS_OF
    assert schedule_is_due(now, None, 24) is True
    legacy = {'attempted_at': now - timedelta(hours=1), 'next_attempt_at': None}
    assert schedule_is_due(now, legacy, 24) is False
    assert schedule_is_due(now, {**legacy, 'attempted_at': now - timedelta(hours=25)}, 24) is True
    claimed = {'attempted_at': now - timedelta(hours=25), 'next_attempt_at': now + timedelta(minutes=10)}
    assert schedule_is_due(now, claimed, 24) is False
    assert schedule_is_due(now, {**claimed, 'next_attempt_at': now - timedelta(seconds=1)}, 24) is True


def test_failed_training_retries_on_backoff_and_success_keeps_the_interval(model_database, monkeypatch):
    registry = _registry(model_database, 'live')
    calls = {'n': 0}

    def boom():
        calls['n'] += 1
        raise ModelError('fit failed')

    monkeypatch.setattr(registry, 'train', boom)
    with pytest.raises(ModelError, match='fit failed'):
        registry.train_if_due(24)
    assert registry.train_if_due(24) is None
    with registry.db.connect() as connection:
        connection.execute("UPDATE model_schedule SET next_attempt_at = clock_timestamp() - interval '1 second'")
    with pytest.raises(ModelError, match='fit failed'):
        registry.train_if_due(24)
    assert calls['n'] == 2
    with registry.db.connect() as connection:
        row = connection.execute('SELECT * FROM model_schedule WHERE source = %s', ('live',)).fetchone()
    assert row['succeeded_at'] is None
    assert row['failures'] == 2
    assert timedelta(minutes=25) < row['next_attempt_at'] - row['attempted_at'] < timedelta(minutes=35)

    def ok():
        calls['n'] += 1
        return {'id': 'trained'}

    monkeypatch.setattr(registry, 'train', ok)
    with registry.db.connect() as connection:
        connection.execute("UPDATE model_schedule SET next_attempt_at = clock_timestamp() - interval '1 second'")
    assert registry.train_if_due(24)['id'] == 'trained'
    assert registry.train_if_due(24) is None
    with registry.db.connect() as connection:
        row = connection.execute('SELECT * FROM model_schedule WHERE source = %s', ('live',)).fetchone()
    assert row['failures'] == 0
    assert row['succeeded_at'] is not None
    assert row['next_attempt_at'] - row['succeeded_at'] > timedelta(hours=23)


def test_legacy_schedule_row_still_waits_out_the_interval(model_database, monkeypatch):
    with model_database.connect() as connection:
        connection.execute('DROP TABLE IF EXISTS model_schedule')
        connection.execute(
            'CREATE TABLE model_schedule (source text PRIMARY KEY, attempted_at timestamptz NOT NULL)',
        )
        connection.execute("INSERT INTO model_schedule VALUES ('live', clock_timestamp())")
    registry = _registry(model_database, 'live')
    with model_database.connect() as connection:
        row = connection.execute('SELECT * FROM model_schedule').fetchone()
    assert row['failures'] == 0
    assert row['succeeded_at'] is None
    assert row['next_attempt_at'] is None
    monkeypatch.setattr(registry, 'train', lambda: {'id': 'later'})
    assert registry.train_if_due(24) is None
    with model_database.connect() as connection:
        connection.execute("UPDATE model_schedule SET attempted_at = clock_timestamp() - interval '25 hours'")
    assert registry.train_if_due(24)['id'] == 'later'
