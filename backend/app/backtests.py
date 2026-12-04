"""Frozen time splits and immutable strategy results."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256

from psycopg.types.json import Jsonb

from .db import Database
from .fixtures import DEMO_AS_OF
from .strategies import StrategyConfig


SCHEMA = '''
CREATE TABLE IF NOT EXISTS backtest_splits (
    source text PRIMARY KEY CHECK (source IN ('demo', 'live')),
    train_start timestamptz NOT NULL,
    validation_start timestamptz NOT NULL,
    test_start timestamptz NOT NULL,
    end_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (train_start < validation_start AND validation_start < test_start AND test_start < end_at)
);
CREATE TABLE IF NOT EXISTS backtest_results (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source text NOT NULL REFERENCES backtest_splits (source),
    strategy_id text NOT NULL,
    strategy_version text NOT NULL,
    segment text NOT NULL CHECK (segment IN ('train', 'validation', 'test')),
    completed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    configuration jsonb NOT NULL,
    report jsonb NOT NULL,
    UNIQUE (source, strategy_id, strategy_version, segment)
);
'''


class InsufficientHistory(ValueError):
    pass


class TestAlreadyUsed(ValueError):
    pass


class StressUnavailable(ValueError):
    pass


STRESS_EXTRA_DELAY_SECONDS = 300
STRESS_SLIPPAGE_MULTIPLIER = 2


def initialize(db: Database) -> None:
    with db.connect() as connection:
        connection.execute('SELECT pg_advisory_xact_lock(3043090)')
        connection.execute(SCHEMA)


def _public_split(row: dict | None) -> dict | None:
    if row is None:
        return None
    return {key: value.isoformat() if isinstance(value, datetime) else value for key, value in row.items()}


def get_split(db: Database, source: str, *, create: bool = False) -> dict | None:
    with db.connect() as connection:
        if create:
            connection.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (f'split:{source}',))
        existing = connection.execute('SELECT * FROM backtest_splits WHERE source = %s', (source,)).fetchone()
        if existing or not create:
            return _public_split(existing)
        cutoff = DEMO_AS_OF - timedelta(hours=12) if source == 'demo' else datetime.now(UTC)
        bounds = connection.execute(
            '''SELECT min(available_at) AS start_at, max(available_at) AS last_at
               FROM token_snapshots WHERE source = %s AND available_at < %s''',
            (source, cutoff),
        ).fetchone()
        start = bounds['start_at']
        last = bounds['last_at']
        if start is None or last <= start:
            raise InsufficientHistory('Collect several distinct observation times to create chronological segments.')
        end = last + timedelta(microseconds=1)
        span = end - start
        validation_start = start + span * 0.6
        test_start = start + span * 0.8
        # A meaningful segment needs time for a signal, delayed entry and exit observations.
        counts = connection.execute(
            '''SELECT count(DISTINCT date_trunc('minute', available_at))
                      FILTER (WHERE available_at < %(validation)s) AS train,
                      count(DISTINCT date_trunc('minute', available_at))
                      FILTER (WHERE available_at >= %(validation)s AND available_at < %(test)s) AS validation,
                      count(DISTINCT date_trunc('minute', available_at))
                      FILTER (WHERE available_at >= %(test)s) AS test
               FROM token_snapshots WHERE source = %(source)s AND available_at < %(end)s''',
            {'source': source, 'validation': validation_start, 'test': test_start, 'end': end},
        ).fetchone()
        if min(counts.values()) < 3:
            raise InsufficientHistory('Need at least three distinct observation minutes in each time segment. Continue collection.')
        row = connection.execute(
            '''INSERT INTO backtest_splits (source, train_start, validation_start, test_start, end_at)
               VALUES (%s, %s, %s, %s, %s) RETURNING *''',
            (source, start, validation_start, test_start, end),
        ).fetchone()
        return _public_split(row)


def _show(row: dict, *, full: bool) -> dict:
    public = {key: value for key, value in row.items() if key not in ('report', 'configuration')}
    report = row['report']
    public['window'] = report['window']
    if full:
        public['report'] = report
        public['configuration'] = row['configuration']
    else:
        public['metrics'] = report['metrics']
        public['without_top_3'] = report['without_top_3']
    return public


def list_results(db: Database, source: str) -> list[dict]:
    with db.connect() as connection:
        rows = connection.execute(
            'SELECT * FROM backtest_results WHERE source = %s ORDER BY completed_at DESC, id DESC', (source,),
        ).fetchall()
    return [_show(row, full=False) for row in rows]


def get_result(db: Database, source: str, result_id: int) -> dict | None:
    with db.connect() as connection:
        row = connection.execute(
            'SELECT * FROM backtest_results WHERE source = %s AND id = %s', (source, result_id),
        ).fetchone()
    return _show(row, full=True) if row else None


def _window_inputs(db: Database, source: str, start: datetime, end: datetime):
    earlier = db.snapshots(start=start - timedelta(hours=6), end=start, source=source)
    observations = db.snapshots(start=start, end=end, source=source)
    if not observations:
        raise InsufficientHistory('This time segment has no available observations.')
    digest = sha256(','.join(str(row.id) for row in (*earlier, *observations)).encode()).hexdigest()
    return earlier, observations, digest


def stress_result(db: Database, source: str, result_id: int) -> dict | None:
    from .execution import run_backtest

    saved = get_result(db, source, result_id)
    if saved is None:
        return None
    if saved['segment'] not in ('train', 'validation'):
        raise StressUnavailable('Stress tests are available for train and validation results.')
    strategy = StrategyConfig.model_validate(saved['configuration'])
    if strategy.version != saved['strategy_version']:
        raise StressUnavailable('The saved result uses a different simulator revision. Run a current backtest first.')
    window = saved['window']
    earlier, observations, digest = _window_inputs(
        db, source, datetime.fromisoformat(window['start']), datetime.fromisoformat(window['end']),
    )
    if digest != window['snapshot_ids_sha256']:
        raise StressUnavailable('The saved observation set has changed. Its stress assumptions cannot be compared safely.')
    baseline = saved['report']
    delayed = run_backtest(
        strategy, observations, warmup=earlier, extra_fill_delay_seconds=STRESS_EXTRA_DELAY_SECONDS,
    )
    higher_slippage = run_backtest(
        strategy, observations, warmup=earlier, slippage_multiplier=STRESS_SLIPPAGE_MULTIPLIER,
    )
    return {
        'mode': source,
        'result_id': result_id,
        'segment': saved['segment'],
        'baseline_fill_delay_seconds': strategy.costs.fill_delay_seconds,
        'stressed_fill_delay_seconds': strategy.costs.fill_delay_seconds + STRESS_EXTRA_DELAY_SECONDS,
        'slippage_multiplier': STRESS_SLIPPAGE_MULTIPLIER,
        'scenarios': [
            {'id': 'baseline', 'metrics': baseline['metrics'], 'equity_curve': baseline['equity_curve']},
            {'id': 'longer-delay', 'metrics': delayed['metrics'], 'equity_curve': delayed['equity_curve']},
            {'id': 'higher-slippage', 'metrics': higher_slippage['metrics'], 'equity_curve': higher_slippage['equity_curve']},
            {
                'id': 'without-top-three',
                'metrics': baseline['without_top_3'],
                'equity_curve': baseline['equity_curve_without_top_3'],
            },
        ],
    }


def run_segment(db: Database, source: str, strategy: StrategyConfig, segment: str) -> dict:
    from .execution import run_backtest

    split = get_split(db, source, create=True)
    boundaries = {
        'train': ('train_start', 'validation_start'),
        'validation': ('validation_start', 'test_start'),
        'test': ('test_start', 'end_at'),
    }
    if segment not in boundaries:
        raise ValueError('Invalid time segment.')
    start_key, end_key = boundaries[segment]
    start, end = (datetime.fromisoformat(split[key]) for key in (start_key, end_key))
    key = (source, strategy.id, strategy.version, segment)
    with db.connect() as connection:
        # A retry or another API worker must observe the committed test before re-evaluating it.
        connection.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (':'.join(key),))
        row = connection.execute(
            '''SELECT * FROM backtest_results
               WHERE source = %s AND strategy_id = %s AND strategy_version = %s AND segment = %s''',
            key,
        ).fetchone()
        if row:
            if segment == 'test':
                raise TestAlreadyUsed('The untouched test has already been used for this strategy version.')
            return _show(row, full=True)
        earlier, observations, snapshot_digest = _window_inputs(db, source, start, end)
        report = run_backtest(strategy, observations, warmup=earlier)
        report['window'] = {
            'start': start.isoformat(), 'end': end.isoformat(), 'observations': len(observations),
            'warmup_observations': len(earlier), 'snapshot_ids_sha256': snapshot_digest,
        }
        row = connection.execute(
            '''INSERT INTO backtest_results (source, strategy_id, strategy_version, segment, configuration, report)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING *''',
            (*key, Jsonb(strategy.model_dump(mode='json')), Jsonb(report)),
        ).fetchone()
        return _show(row, full=True)
