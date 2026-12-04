"""Versioned model research, paired paper evidence, and explicit deployments."""

from datetime import datetime, timedelta
from functools import lru_cache
from math import ceil
from statistics import mean
from uuid import uuid4

from psycopg.types.json import Jsonb

from .backtests import InsufficientHistory, get_split
from .execution import run_backtest
from .forward import DEMO_FORWARD_START, ForwardTester
from .learner import Scorer, TrainingError, fit_walk_forward
from .strategies import StrategyConfig, load_strategies


SCORE_THRESHOLD = 0.55
EVALUATION_STRATEGY = 'launch-momentum'
SCHEMA = '''
CREATE TABLE IF NOT EXISTS model_versions (
    id text PRIMARY KEY,
    source text NOT NULL CHECK (source IN ('live', 'demo')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    baseline_id text REFERENCES model_versions (id),
    artifact text NOT NULL,
    dataset jsonb NOT NULL,
    lineage jsonb NOT NULL,
    walk_forward jsonb NOT NULL,
    out_of_sample jsonb NOT NULL,
    policy jsonb NOT NULL,
    threshold double precision NOT NULL CHECK (threshold BETWEEN 0 AND 1)
);
CREATE INDEX IF NOT EXISTS model_versions_source_idx ON model_versions (source, created_at DESC, id);
CREATE TABLE IF NOT EXISTS model_trials (
    version_id text PRIMARY KEY REFERENCES model_versions (id),
    started_at timestamptz NOT NULL,
    end_at timestamptz NOT NULL,
    min_trades integer NOT NULL CHECK (min_trades > 0),
    state text NOT NULL CHECK (state IN ('running', 'ready', 'failed', 'approved', 'superseded')),
    evidence jsonb,
    CHECK (started_at < end_at)
);
CREATE TABLE IF NOT EXISTS model_deployments (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source text NOT NULL CHECK (source IN ('live', 'demo')),
    version_id text NOT NULL REFERENCES model_versions (id),
    previous_version_id text REFERENCES model_versions (id),
    action text NOT NULL CHECK (action IN ('approve', 'rollback')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    forward_run_id text NOT NULL,
    evidence jsonb
);
CREATE INDEX IF NOT EXISTS model_deployments_source_idx ON model_deployments (source, id DESC);
CREATE TABLE IF NOT EXISTS model_alerts (
    deployment_id bigint PRIMARY KEY REFERENCES model_deployments (id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    detail jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS model_schedule (
    source text PRIMARY KEY CHECK (source IN ('live', 'demo')),
    attempted_at timestamptz NOT NULL,
    succeeded_at timestamptz,
    failures integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz
);
ALTER TABLE model_schedule ADD COLUMN IF NOT EXISTS succeeded_at timestamptz;
ALTER TABLE model_schedule ADD COLUMN IF NOT EXISTS failures integer NOT NULL DEFAULT 0;
ALTER TABLE model_schedule ADD COLUMN IF NOT EXISTS next_attempt_at timestamptz;
'''

# A failed attempt retries on this backoff, doubling until it reaches the success interval.
RETRY_BASE = timedelta(minutes=15)


def failure_backoff(failures: int, interval: timedelta) -> timedelta:
    """How long to wait after a failed attempt. Never longer than the success interval."""
    if failures < 1:
        raise ValueError('Failure count must be positive.')
    if interval <= timedelta(0):
        raise ValueError('Retrain interval must be positive.')
    steps = min(failures - 1, 8)
    return min(RETRY_BASE * (2 ** steps), interval)


def schedule_is_due(now: datetime, row: dict | None, interval_hours: int) -> bool:
    """Due when no claim is outstanding. Legacy rows use attempted_at as that claim."""
    if interval_hours < 1:
        raise ValueError('Retrain interval must be at least one hour.')
    if row is None:
        return True
    if row['next_attempt_at'] is not None:
        return now >= row['next_attempt_at']
    return now - row['attempted_at'] >= timedelta(hours=interval_hours)


class ModelError(ValueError):
    pass


@lru_cache(maxsize=16)
def _scorer(artifact: str) -> Scorer:
    return Scorer(artifact)


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _trial_lane(version_id: str, role: str) -> str:
    return f'model:{version_id}:{role}'


class ModelRegistry:
    def __init__(self, db, mode, forward: ForwardTester, *, challenger_days=7, min_forward_trades=100):
        self.db = db
        self.mode = mode
        self.forward = forward
        self.challenger_days = challenger_days
        self.min_forward_trades = min_forward_trades

    def initialize(self) -> None:
        with self.db.connect() as connection:
            connection.execute('SELECT pg_advisory_xact_lock(3043092)')
            connection.execute(SCHEMA)

    def _lock(self, connection, *, paper=False):
        connection.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (f'model:{self.mode}',))
        if paper:
            connection.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (f'paper:{self.mode}',))

    def _active(self, connection):
        return connection.execute(
            'SELECT * FROM model_deployments WHERE source = %s ORDER BY id DESC LIMIT 1', (self.mode,),
        ).fetchone()

    def _version(self, connection, version_id):
        if version_id is None:
            return None
        return connection.execute(
            'SELECT * FROM model_versions WHERE source = %s AND id = %s', (self.mode, version_id),
        ).fetchone()

    def _clock(self, connection):
        if self.mode == 'demo':
            row = connection.execute("SELECT max(available_at) AS now FROM token_snapshots WHERE source = 'demo'").fetchone()
            return row['now'] or DEMO_FORWARD_START
        return connection.execute('SELECT clock_timestamp() AS now').fetchone()['now']

    def train(self) -> dict:
        try:
            split = get_split(self.db, self.mode, create=True)
        except InsufficientHistory as error:
            raise ModelError(str(error)) from error
        excluded_start, excluded_end = (_time(split[key]) for key in ('test_start', 'end_at'))
        snapshots = self.db.snapshots(end=excluded_start, source=self.mode)
        if self.mode == 'live':
            snapshots += self.db.snapshots(start=excluded_end, source=self.mode)
        with self.db.connect() as connection:
            self._lock(connection)
            champion = self._active(connection)
            baseline_id = champion['version_id'] if champion else None
            incumbent = self._version(connection, baseline_id)
            last = connection.execute(
                '''SELECT max((out_of_sample->>'end_at')::timestamptz) AS cutoff
                   FROM model_versions WHERE source = %s''', (self.mode,),
            ).fetchone()['cutoff']
            holdout_after = max((time for time in (
                last, _time(incumbent['dataset']['training_labels_until']) if incumbent else None,
            ) if time is not None), default=None)
            policy = load_strategies().get(EVALUATION_STRATEGY)
            if policy is None:
                raise ModelError(f'The model evaluation strategy {EVALUATION_STRATEGY} is missing.')
            try:
                fit = fit_walk_forward(snapshots, policy, holdout_after=holdout_after)
            except TrainingError as error:
                raise ModelError(str(error)) from error
            window = fit.out_of_sample
            start, end = _time(window['start_at']), _time(window['end_at'])
            oos = [snap for snap in snapshots if start <= snap.available_at < end]
            warmup = [snap for snap in snapshots if start - timedelta(hours=6) <= snap.available_at < start]
            challenger = self._evaluate(oos, warmup, policy, fit.artifact, SCORE_THRESHOLD)
            reference = self._evaluate(oos, warmup, policy, incumbent['artifact'] if incumbent else None,
                                       incumbent['threshold'] if incumbent else None)
            passed = bool(challenger['trade_count'] and reference['trade_count']
                          and challenger['total_return_pct'] > reference['total_return_pct'])
            comparison = {**window, 'challenger': challenger, 'incumbent': reference, 'passed': passed}
            version_id = uuid4().hex[:12]
            policy_record = {'strategy_id': policy.id, 'strategy_version': policy.version,
                             'strategy_name': policy.name, 'config': policy.model_dump(mode='json')}
            lineage = {**fit.lineage, 'strategy_untouched_test': {'start_at': excluded_start.isoformat(),
                       'end_at': excluded_end.isoformat()}, 'comparison_snapshot_ids': [row.id for row in oos],
                       'comparison_warmup_ids': [row.id for row in warmup]}
            connection.execute(
                '''INSERT INTO model_versions
                   (id, source, baseline_id, artifact, dataset, lineage, walk_forward, out_of_sample, policy, threshold)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)''',
                (version_id, self.mode, baseline_id, fit.artifact, Jsonb(fit.manifest), Jsonb(lineage),
                 Jsonb(fit.walk_forward), Jsonb(comparison), Jsonb(policy_record), SCORE_THRESHOLD),
            )
            self._start_next_trial(connection, baseline_id)
        return next(row for row in self.status()['versions'] if row['id'] == version_id)

    @staticmethod
    def _evaluate(rows, warmup, policy, artifact, threshold):
        score = None
        if artifact is not None:
            scores = dict(zip((row.id for row in rows), _scorer(artifact).many(rows)))
            score = lambda row: scores.get(row.id)
        return run_backtest(policy, rows, warmup=warmup, score=score, minimum_score=threshold)['metrics']

    def train_if_due(self, interval_hours: int):
        """Train when the success interval has elapsed. Failures retry on backoff.

        The claim is the full interval so a second worker does not start the same run.
        A raised error shortens the claim to the backoff. A killed process keeps the
        interval claim and does not hot-loop.
        """
        if interval_hours < 1:
            raise ValueError('Retrain interval must be at least one hour.')
        with self.db.connect() as connection:
            self._lock(connection)
            now = connection.execute('SELECT clock_timestamp() AS now').fetchone()['now']
            row = connection.execute('SELECT * FROM model_schedule WHERE source = %s', (self.mode,)).fetchone()
            if not schedule_is_due(now, row, interval_hours):
                return None
            connection.execute(
                '''INSERT INTO model_schedule (source, attempted_at, succeeded_at, failures, next_attempt_at)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (source) DO UPDATE SET
                     attempted_at = EXCLUDED.attempted_at,
                     next_attempt_at = EXCLUDED.next_attempt_at''',
                (self.mode, now, row['succeeded_at'] if row else None, int(row['failures']) if row else 0,
                 now + timedelta(hours=interval_hours)),
            )
        try:
            result = self.train()
        except Exception:
            self._record_training_failure(interval_hours)
            raise
        self._record_training_success(interval_hours)
        return result

    def _record_training_failure(self, interval_hours: int) -> None:
        with self.db.connect() as connection:
            self._lock(connection)
            now = connection.execute('SELECT clock_timestamp() AS now').fetchone()['now']
            row = connection.execute(
                'SELECT failures FROM model_schedule WHERE source = %s', (self.mode,),
            ).fetchone()
            failures = (int(row['failures']) if row else 0) + 1
            delay = failure_backoff(failures, timedelta(hours=interval_hours))
            connection.execute(
                '''UPDATE model_schedule
                   SET failures = %s, attempted_at = %s, next_attempt_at = %s
                   WHERE source = %s''',
                (failures, now, now + delay, self.mode),
            )

    def _record_training_success(self, interval_hours: int) -> None:
        with self.db.connect() as connection:
            self._lock(connection)
            now = connection.execute('SELECT clock_timestamp() AS now').fetchone()['now']
            connection.execute(
                '''UPDATE model_schedule
                   SET failures = 0, attempted_at = %s, succeeded_at = %s, next_attempt_at = %s
                   WHERE source = %s''',
                (now, now, now + timedelta(hours=interval_hours), self.mode),
            )

    def _start_next_trial(self, connection, baseline_id):
        if connection.execute(
            '''SELECT 1 FROM model_trials t JOIN model_versions v ON v.id = t.version_id
               WHERE v.source = %s AND t.state IN ('running', 'ready') LIMIT 1''', (self.mode,),
        ).fetchone():
            return
        version = connection.execute(
            '''SELECT v.id, v.policy, v.threshold FROM model_versions v LEFT JOIN model_trials t ON t.version_id = v.id
               WHERE v.source = %s AND v.baseline_id IS NOT DISTINCT FROM %s
                 AND (v.out_of_sample->>'passed')::boolean AND t.version_id IS NULL
               ORDER BY v.created_at DESC, v.id LIMIT 1''', (self.mode, baseline_id),
        ).fetchone()
        if not version:
            return
        start = DEMO_FORWARD_START if self.mode == 'demo' else self._clock(connection)
        end = start + timedelta(days=self.challenger_days)
        version_id = version['id']
        policy = StrategyConfig.model_validate(version['policy']['config'])
        incumbent = self._version(connection, baseline_id)
        self.forward.ensure_lane(_trial_lane(version_id, 'challenger'), policy, start, end_at=end,
                                 model_version=version_id, minimum_score=version['threshold'], connection=connection)
        self.forward.ensure_lane(_trial_lane(version_id, 'incumbent'), policy, start, end_at=end,
                                 model_version=baseline_id, minimum_score=incumbent['threshold'] if incumbent else None,
                                 connection=connection)
        connection.execute(
            'INSERT INTO model_trials VALUES (%s, %s, %s, %s, %s, NULL)',
            (version_id, start, end, self.min_forward_trades, 'running'),
        )

    def _trial(self, connection, version_id):
        return connection.execute('SELECT * FROM model_trials WHERE version_id = %s', (version_id,)).fetchone()

    def _read_evidence(self, connection, trial) -> dict:
        if trial['evidence'] is not None:
            return trial['evidence']
        version_id = trial['version_id']
        challenger = self.forward.lane_report(_trial_lane(version_id, 'challenger'), connection=connection)
        incumbent = self.forward.lane_report(_trial_lane(version_id, 'incumbent'), connection=connection)
        expected = connection.execute(
            '''SELECT id FROM token_snapshots WHERE source = %s AND available_at > %s AND available_at < %s
               ORDER BY available_at DESC, id DESC LIMIT 1''', (self.mode, trial['started_at'], trial['end_at']),
        ).fetchone()
        last_id = expected['id'] if expected else None
        synced = bool(challenger and incumbent and challenger['last_snapshot_id'] == incumbent['last_snapshot_id'] == last_id)
        remaining_seconds = max(0, ceil((trial['end_at'] - self._clock(connection)).total_seconds()))
        reached_end = remaining_seconds == 0
        challenger_metrics = challenger['metrics'] if challenger else None
        incumbent_metrics = incumbent['metrics'] if incumbent else None
        enough = bool(challenger_metrics and incumbent_metrics and min(
            challenger_metrics['trade_count'], incumbent_metrics['trade_count'],
        ) >= trial['min_trades'])
        better = bool(challenger_metrics and incumbent_metrics
                      and challenger_metrics['total_return_pct'] > incumbent_metrics['total_return_pct'])
        if not reached_end:
            reason = 'Paper evaluation window is still in progress.'
        elif not synced:
            reason = 'Both paper portfolios must finish the same observation window.'
        elif not enough:
            reason = 'Both portfolios need more settled trades to establish a paper result.'
        elif not better:
            reason = 'Challenger did not outperform the incumbent in the paper window.'
        else:
            reason = None
        return {
            'challenger': challenger_metrics, 'incumbent': incumbent_metrics,
            'passed': reason is None, 'reason': reason, 'complete': reached_end and synced,
            'remaining_seconds': remaining_seconds,
            'started_at': trial['started_at'].isoformat(), 'end_at': trial['end_at'].isoformat(),
            'days_required': (trial['end_at'] - trial['started_at']).days,
            'trades_required': trial['min_trades'], 'last_snapshot_id': last_id,
        }

    def _archive_trial(self, connection, version_id, state, evidence):
        self.forward.set_lane_enabled(_trial_lane(version_id, 'challenger'), False, connection=connection)
        self.forward.set_lane_enabled(_trial_lane(version_id, 'incumbent'), False, connection=connection)
        connection.execute('UPDATE model_trials SET state = %s, evidence = %s WHERE version_id = %s',
                           (state, Jsonb(evidence), version_id))

    def _advance_trials(self, connection, baseline_id):
        rows = connection.execute(
            '''SELECT t.*, v.baseline_id FROM model_trials t JOIN model_versions v ON v.id = t.version_id
               WHERE v.source = %s AND t.state IN ('running', 'ready')''', (self.mode,),
        ).fetchall()
        for trial in rows:
            evidence = self._read_evidence(connection, trial)
            if trial['baseline_id'] != baseline_id:
                self._archive_trial(connection, trial['version_id'], 'superseded', evidence)
            elif trial['state'] == 'running' and evidence['complete']:
                self._archive_trial(connection, trial['version_id'], 'ready' if evidence['passed'] else 'failed', evidence)
        self._start_next_trial(connection, baseline_id)

    def _publish(self, connection, version, action, previous_id, evidence):
        active = self._active(connection)
        if active:
            self.forward.set_lane_enabled(active['forward_run_id'], False, connection=connection)
        run_id = f"model:{version['id']}:deployment:{uuid4().hex[:8]}"
        policy = StrategyConfig.model_validate(version['policy']['config'])
        self.forward.ensure_lane(run_id, policy, self._clock(connection), model_version=version['id'],
                                 minimum_score=version['threshold'], connection=connection)
        row = connection.execute(
            '''INSERT INTO model_deployments (source, version_id, previous_version_id, action, forward_run_id, evidence)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING *''',
            (self.mode, version['id'], previous_id, action, run_id, Jsonb(evidence) if evidence else None),
        ).fetchone()
        self._advance_trials(connection, version['id'])
        return row

    def approve(self, version_id):
        with self.db.connect() as connection:
            self._lock(connection, paper=True)
            version = self._version(connection, version_id)
            if not version:
                raise ModelError('Model version was not found in this data mode.')
            active = self._active(connection)
            baseline_id = active['version_id'] if active else None
            if not version['out_of_sample']['passed']:
                raise ModelError('The challenger must first beat the incumbent on unseen data.')
            if version['baseline_id'] != baseline_id:
                raise ModelError('The incumbent changed after this trial was evaluated.')
            trial = self._trial(connection, version_id)
            if trial is None or trial['state'] not in ('running', 'ready'):
                raise ModelError('This version has no eligible paper trial.')
            evidence = self._read_evidence(connection, trial)
            if not evidence['passed']:
                raise ModelError(evidence['reason'])
            self._archive_trial(connection, version_id, 'approved', evidence)
            return self._publish(connection, version, 'approve', baseline_id, evidence)

    def _rollback_target(self, connection, active):
        if not active:
            return None
        row = connection.execute(
            '''SELECT version_id FROM model_deployments WHERE source = %s AND action = 'approve'
               AND id < (SELECT min(id) FROM model_deployments WHERE source = %s AND version_id = %s)
               ORDER BY id DESC LIMIT 1''', (self.mode, self.mode, active['version_id']),
        ).fetchone()
        return row['version_id'] if row else None

    def rollback(self, version_id=None):
        with self.db.connect() as connection:
            self._lock(connection, paper=True)
            active = self._active(connection)
            version_id = version_id or self._rollback_target(connection, active)
            version = self._version(connection, version_id)
            if not active or not version or version_id == active['version_id']:
                raise ModelError('Select a previously approved version to roll back to.')
            approved = connection.execute(
                "SELECT 1 FROM model_deployments WHERE source = %s AND version_id = %s AND action = 'approve' LIMIT 1",
                (self.mode, version_id),
            ).fetchone()
            if not approved:
                raise ModelError('Rollback requires a previously approved model.')
            return self._publish(connection, version, 'rollback', active['version_id'], None)

    def scorers(self):
        with self.db.connect() as connection:
            rows = connection.execute(
                '''SELECT v.id, v.artifact FROM model_versions v JOIN (
                   SELECT DISTINCT model_version FROM forward_runs WHERE source = %s AND enabled AND model_version IS NOT NULL
                   ) a ON a.model_version = v.id WHERE v.source = %s''', (self.mode, self.mode),
            ).fetchall()
        return {row['id']: _scorer(row['artifact']) for row in rows}

    def champion_scorer(self) -> Scorer | None:
        with self.db.connect() as connection:
            active = self._active(connection)
            version = self._version(connection, active['version_id']) if active else None
        return _scorer(version['artifact']) if version else None

    def champion_scores(self, snapshots) -> dict[str, float]:
        scorer = self.champion_scorer()
        if scorer is None:
            return {}
        return dict(zip((snap.mint for snap in snapshots), scorer.many(snapshots)))

    def detect_drift(self):
        with self.db.connect() as connection:
            self._lock(connection, paper=True)
            active = self._active(connection)
            active_id = active['version_id'] if active else None
            self._advance_trials(connection, active_id)
            if active is None or self.mode != 'live':
                return None
            version = self._version(connection, active_id)
            report = self.forward.lane_report(active['forward_run_id'], connection=connection)
            recent = report['recent_outcomes'] if report else []
            if len(recent) < 20:
                return None
            expected = version['out_of_sample']['challenger']['average_trade_usd']
            actual = mean(row['pnl_usd'] for row in recent)
            if expected - actual < max(5.0, abs(expected) / 2):
                return None
            detail = {'version_id': active_id, 'expected_average_trade_usd': expected, 'observed_average_trade_usd': actual,
                      'sample_trades': len(recent), 'confidence_warning': len(recent) < 100,
                      'message': 'Recent live paper trades underperform the champion’s out-of-sample average.'}
            row = connection.execute(
                '''INSERT INTO model_alerts (deployment_id, detail) VALUES (%s, %s)
                   ON CONFLICT (deployment_id) DO NOTHING RETURNING created_at''', (active['id'], Jsonb(detail)),
            ).fetchone()
            return {**detail, **row} if row else None

    def dataset(self, version_id):
        with self.db.connect() as connection:
            version = self._version(connection, version_id)
        if not version:
            raise ModelError('Model version was not found in this data mode.')
        return {'id': version_id, 'dataset': version['dataset'], 'lineage': version['lineage'], 'policy': version['policy']}

    def status(self):
        with self.db.connect() as connection:
            active = self._active(connection)
            active_id = active['version_id'] if active else None
            rows = connection.execute(
                '''SELECT v.id, v.created_at, v.baseline_id, v.dataset, v.walk_forward, v.out_of_sample, v.policy, v.threshold,
                          t.state AS trial_state, t.version_id, t.started_at, t.end_at, t.min_trades, t.evidence
                   FROM model_versions v LEFT JOIN model_trials t ON t.version_id = v.id
                   WHERE v.source = %s ORDER BY v.created_at DESC, v.id''', (self.mode,),
            ).fetchall()
            versions = []
            for row in rows:
                version_id = row['id']
                evidence = self._read_evidence(connection, row) if row['trial_state'] else None
                can_approve = bool(row['baseline_id'] == active_id and row['trial_state'] in ('running', 'ready')
                                   and evidence and evidence['passed'])
                if version_id == active_id:
                    state = 'champion'
                elif can_approve:
                    state = 'approval_ready'
                elif not row['out_of_sample']['passed']:
                    state = 'oos_failed'
                elif row['trial_state'] == 'failed':
                    state = 'paper_failed'
                elif row['baseline_id'] != active_id or row['trial_state'] in ('approved', 'superseded'):
                    state = 'superseded'
                else:
                    state = 'paper_trial' if row['trial_state'] else 'queued'
                versions.append({key: row[key] for key in ('id', 'created_at', 'baseline_id', 'dataset',
                                 'walk_forward', 'out_of_sample', 'policy', 'threshold')} | {
                                     'state': state, 'forward': evidence, 'can_approve': can_approve,
                                 })
            history = connection.execute(
                '''SELECT id, version_id, previous_version_id, action, created_at, forward_run_id
                   FROM model_deployments WHERE source = %s ORDER BY id DESC''', (self.mode,),
            ).fetchall()
            alerts = connection.execute(
                '''SELECT a.created_at, a.detail FROM model_alerts a JOIN model_deployments d ON d.id = a.deployment_id
                   WHERE d.source = %s ORDER BY a.created_at DESC''', (self.mode,),
            ).fetchall()
            return {
                'mode': self.mode, 'champion_id': active_id, 'rollback_id': self._rollback_target(connection, active),
                'approval_requirements': {'evaluation_window_days': self.challenger_days,
                                          'trades_per_portfolio': self.min_forward_trades},
                'versions': versions, 'alerts': [{**row['detail'], 'created_at': row['created_at']} for row in alerts],
                'deployment_history': history,
                'active_forward': self.forward.lane_report(active['forward_run_id'], connection=connection) if active else None,
            }
