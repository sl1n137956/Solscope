"""Durable paper execution over chronological, point-in-time observations."""

from collections.abc import Callable, Mapping
from calendar import monthrange
from datetime import UTC, date, datetime, time, timedelta
from math import isfinite
import logging
from time import sleep
from typing import Literal

from psycopg import OperationalError
from psycopg.types.json import Jsonb

from .analytics import display_points, summarize
from .db import Database, READ_FIELDS
from .execution import Engine
from .fixtures import DEMO_AS_OF
from .strategies import StrategyConfig, load_strategies
from .tokens import Snapshot


LOG = logging.getLogger(__name__)
DEMO_FORWARD_START = DEMO_AS_OF - timedelta(hours=12)
# Fallback when LISTEN misses a commit or the connection drops. Notify wake is much faster.
SNAPSHOT_POLL_SECONDS = 2.0
EVENT_TYPES = ('signal', 'filled', 'failed', 'blocked', 'cancelled', 'outcome')
Scorer = Callable[[Snapshot], float | None]

SCHEMA = '''
CREATE TABLE IF NOT EXISTS forward_runs (
    source text NOT NULL CHECK (source IN ('live', 'demo')),
    run_id text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('strategy', 'model')),
    strategy_id text NOT NULL,
    strategy_version text NOT NULL,
    config jsonb NOT NULL,
    started_at timestamptz NOT NULL,
    latest_at timestamptz,
    last_snapshot_id bigint REFERENCES token_snapshots (id),
    state jsonb,
    model_version text,
    minimum_score double precision,
    enabled boolean NOT NULL DEFAULT true,
    PRIMARY KEY (source, run_id),
    CHECK ((model_version IS NULL) = (minimum_score IS NULL)),
    CHECK (minimum_score IS NULL OR minimum_score BETWEEN 0 AND 1),
    CHECK ((latest_at IS NULL) = (last_snapshot_id IS NULL))
);
ALTER TABLE forward_runs ADD COLUMN IF NOT EXISTS end_at timestamptz;
CREATE TABLE IF NOT EXISTS forward_equity (
    source text NOT NULL,
    run_id text NOT NULL,
    snapshot_id bigint NOT NULL REFERENCES token_snapshots (id),
    event_at timestamptz NOT NULL,
    equity_usd double precision NOT NULL,
    PRIMARY KEY (source, run_id, snapshot_id),
    FOREIGN KEY (source, run_id) REFERENCES forward_runs (source, run_id)
);
CREATE INDEX IF NOT EXISTS forward_equity_time_idx
    ON forward_equity (source, run_id, event_at, snapshot_id);
CREATE TABLE IF NOT EXISTS forward_events (
    source text NOT NULL,
    run_id text NOT NULL,
    snapshot_id bigint NOT NULL REFERENCES token_snapshots (id),
    event_index int NOT NULL,
    event_at timestamptz NOT NULL,
    event_type text NOT NULL,
    payload jsonb NOT NULL,
    PRIMARY KEY (source, run_id, snapshot_id, event_index),
    FOREIGN KEY (source, run_id) REFERENCES forward_runs (source, run_id)
);
CREATE INDEX IF NOT EXISTS forward_events_time_idx
    ON forward_events (source, event_at DESC, snapshot_id DESC, event_index DESC);
CREATE INDEX IF NOT EXISTS forward_outcomes_run_idx
    ON forward_events (source, run_id, event_at, snapshot_id, event_index) WHERE event_type = 'outcome';
CREATE INDEX IF NOT EXISTS forward_outcomes_position_idx
    ON forward_events (source, run_id, (payload->>'entry_order_id'), event_at) WHERE event_type = 'outcome';
CREATE INDEX IF NOT EXISTS forward_fills_order_idx
    ON forward_events (source, run_id, (payload->>'order_id')) WHERE event_type = 'filled';
'''


class ForwardTester:
    def __init__(self, db: Database, mode: Literal['live', 'demo']):
        self.db = db
        self.mode = mode

    def initialize(self) -> None:
        with self.db.connect() as connection:
            connection.execute('SELECT pg_advisory_xact_lock(3043091)')
            connection.execute(SCHEMA)

    def ensure_lane(
        self, run_id: str, config: StrategyConfig, start_at: datetime, *,
        kind: Literal['strategy', 'model'] = 'model', model_version: str | int | None = None,
        minimum_score: float | None = None, end_at: datetime | None = None, connection=None,
    ) -> bool:
        if connection is None:
            with self.db.connect() as connection:
                return self.ensure_lane(run_id, config, start_at, kind=kind, model_version=model_version,
                                        minimum_score=minimum_score, end_at=end_at, connection=connection)
        if start_at.utcoffset() is None:
            raise ValueError('Forward lane start must include a timezone.')
        if end_at is not None and (end_at.utcoffset() is None or end_at <= start_at):
            raise ValueError('Forward lane end must include a timezone and follow its start.')
        row = connection.execute(
            '''INSERT INTO forward_runs
               (source, run_id, kind, strategy_id, strategy_version, config, started_at, model_version, minimum_score, end_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (source, run_id) DO NOTHING RETURNING run_id''',
            (self.mode, run_id, kind, config.id, config.version, Jsonb(config.model_dump(mode='json')),
             start_at, str(model_version) if model_version is not None else None, minimum_score, end_at),
        ).fetchone()
        return row is not None

    def set_lane_enabled(self, run_id: str, enabled: bool, *, connection=None) -> None:
        if connection is None:
            with self.db.connect() as connection:
                self.set_lane_enabled(run_id, enabled, connection=connection)
                return
        connection.execute('UPDATE forward_runs SET enabled = %s WHERE source = %s AND run_id = %s',
                           (enabled, self.mode, run_id))

    def sync_strategies(self) -> None:
        with self.db.connect() as connection:
            start_at = DEMO_FORWARD_START if self.mode == 'demo' else connection.execute(
                'SELECT clock_timestamp() AS started_at',
            ).fetchone()['started_at']
            for config in load_strategies().values():
                self.ensure_lane(f'{config.id}:{config.version}', config, start_at,
                                 kind='strategy', connection=connection)

    def process_available(self, *, scorers: Mapping[str, Scorer] | None = None, batch_size: int = 250) -> int:
        """Advance every enabled paper lane using the durable database cursor."""
        if batch_size < 1:
            raise ValueError('Forward batch size must be positive.')
        known_scorers = {str(version): scorer for version, scorer in (scorers or {}).items()}
        with self.db.connect() as connection:
            connection.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (f'paper:{self.mode}',))
            lanes = connection.execute(
                'SELECT * FROM forward_runs WHERE source = %s AND enabled ORDER BY run_id FOR UPDATE',
                (self.mode,),
            ).fetchall()
            count = 0
            for lane in lanes:
                scorer = known_scorers.get(lane['model_version'])
                if lane['model_version'] is not None and scorer is None:
                    continue
                count += self._advance_lane(connection, lane, scorer, batch_size)
            if self.mode == 'live':
                self._ack_outbox(connection, list(known_scorers))
            return count

    def _ack_outbox(self, connection, runnable_models: list[str]) -> None:
        """Ack snapshots every runnable lane has consumed, or that sit outside its window.

        Lane cursors updated earlier in this transaction are the exactly-once record.
        A crash rolls the acknowledgement back with those cursors.
        """
        connection.execute(
            '''UPDATE snapshot_outbox AS outbox
               SET published_at = clock_timestamp()
               WHERE published_at IS NULL
                 AND EXISTS (
                     SELECT 1 FROM token_snapshots AS snap
                     WHERE snap.id = outbox.snapshot_id AND snap.source = %(source)s
                 )
                 AND NOT EXISTS (
                     SELECT 1
                     FROM token_snapshots AS snap
                     JOIN forward_runs AS lane ON lane.source = snap.source AND lane.enabled
                     WHERE snap.id = outbox.snapshot_id
                       AND (lane.model_version IS NULL OR lane.model_version = ANY(%(models)s::text[]))
                       AND (lane.end_at IS NULL OR snap.available_at < lane.end_at)
                       AND snap.available_at > lane.started_at
                       AND (
                           lane.last_snapshot_id IS NULL
                           OR (snap.available_at, snap.id) > (lane.latest_at, lane.last_snapshot_id)
                       )
                 )''',
            {'source': self.mode, 'models': runnable_models},
        )

    def _advance_lane(self, connection, lane: dict, scorer: Scorer | None, batch_size: int) -> int:
        rows = connection.execute(
            f'''SELECT {READ_FIELDS} FROM token_snapshots
                WHERE source = %(source)s AND available_at > %(start)s
                  AND available_at < COALESCE(%(end)s::timestamptz, 'infinity'::timestamptz)
                  AND (available_at, id) > (%(cursor_time)s, %(cursor_id)s)
                ORDER BY available_at, id LIMIT %(limit)s''',
            {'source': self.mode, 'start': lane['started_at'], 'end': lane['end_at'],
             'cursor_time': lane['latest_at'] or lane['started_at'],
             'cursor_id': lane['last_snapshot_id'] or 0, 'limit': batch_size},
        ).fetchall()
        if not rows:
            return 0
        config = StrategyConfig.model_validate(lane['config'])
        if config.version != lane['strategy_version']:
            # A simulator revision can change artifacts; old ledgers remain available for review.
            self.set_lane_enabled(lane['run_id'], False, connection=connection)
            return 0
        engine = Engine(config, lane['state'])
        if lane['state'] is None:
            self._prime(connection, engine, lane['started_at'])
        run_id = lane['run_id']
        events = []
        marks = []
        previous_equity = engine.equity_usd
        for index, row in enumerate(rows):
            snapshot = Snapshot(**row)
            model_score = scorer(snapshot) if scorer else None
            score = float(model_score) if model_score is not None and isfinite(model_score) else None
            for event_index, event in enumerate(engine.step(snapshot, entry_score=score, minimum_score=lane['minimum_score'])):
                events.append((self.mode, run_id, snapshot.id, event_index, snapshot.available_at,
                               event['type'], Jsonb(event)))
            equity = engine.equity_usd
            if equity != previous_equity or index == len(rows) - 1:
                marks.append((self.mode, run_id, snapshot.id, snapshot.available_at, equity))
            previous_equity = equity
        with connection.cursor() as cursor:
            cursor.executemany('INSERT INTO forward_events VALUES (%s, %s, %s, %s, %s, %s, %s)', events)
            cursor.executemany('INSERT INTO forward_equity VALUES (%s, %s, %s, %s, %s)', marks)
        connection.execute(
            'UPDATE forward_runs SET state = %s, last_snapshot_id = %s, latest_at = %s WHERE source = %s AND run_id = %s',
            (Jsonb(engine.state_dict()), rows[-1]['id'], snapshot.available_at, self.mode, run_id),
        )
        return len(rows)

    def _prime(self, connection, engine: Engine, start_at: datetime) -> None:
        quotes = connection.execute(
            f'''SELECT {READ_FIELDS} FROM token_snapshots
                WHERE source = %s AND available_at >= %s AND available_at <= %s ORDER BY available_at, id''',
            (self.mode, start_at - timedelta(hours=6), start_at),
        )
        for row in quotes:
            engine.step(Snapshot(**row), warmup=True)

    def _drain(self, scorers: Mapping[str, Scorer] | None = None) -> int:
        total = 0
        while count := self.process_available(scorers=scorers):
            total += count
        return total

    def replay_demo(self, *, scorers: Mapping[str, Scorer] | None = None) -> int:
        if self.mode != 'demo':
            raise ValueError('Demo replay requires the demo data mode.')
        self.sync_strategies()
        return self._drain(scorers)

    def active_mints(self) -> list[str]:
        """Prioritize open positions, then outstanding orders, during collection."""
        with self.db.connect() as connection:
            rows = connection.execute(
                '''SELECT state->'positions' AS positions, state->'orders' AS orders
                   FROM forward_runs WHERE source = %s AND enabled AND state IS NOT NULL ORDER BY run_id''',
                (self.mode,),
            ).fetchall()
        return list(dict.fromkeys(mint for key in ('positions', 'orders') for row in rows for mint in row[key]))

    def run_live(self, scorer_provider: Callable[[], Mapping[str, Scorer]] | None = None) -> None:
        """Wake from Postgres NOTIFY and poll on a short timeout so a missed notify still catches up."""
        if self.mode != 'live':
            raise ValueError('Live paper worker requires the live data mode.')
        self.sync_strategies()
        listener = self.db.snapshot_listener()
        while True:
            try:
                processed = self._drain(scorer_provider() if scorer_provider else None)
                if processed:
                    LOG.info('Advanced %s live snapshots', processed)
                listener.wait(SNAPSHOT_POLL_SECONDS)
            except OperationalError as error:
                LOG.warning('Paper database unavailable (%s)', type(error).__name__)
                listener.close()
                sleep(SNAPSHOT_POLL_SECONDS)

    def lane_report(self, run_id: str, *, connection=None) -> dict | None:
        if connection is None:
            with self.db.connect() as connection:
                return self.lane_report(run_id, connection=connection)
        row = connection.execute('SELECT * FROM forward_runs WHERE source = %s AND run_id = %s',
                                 (self.mode, run_id)).fetchone()
        return self._report(connection, row) if row else None

    def reports(self, *, validation_by_strategy: Mapping[tuple[str, str], dict] | None = None) -> dict:
        with self.db.connect() as connection:
            lanes = connection.execute(
                '''SELECT * FROM forward_runs WHERE source = %s AND kind = 'strategy'
                   ORDER BY strategy_id, started_at DESC''', (self.mode,),
            ).fetchall()
            reports = [self._report(connection, row) for row in lanes]
        validation = validation_by_strategy or {}
        for report in reports:
            baseline = validation.get((report['strategy_id'], report['strategy_version']))
            reason = _underperformance(baseline, report['metrics'])
            report.update(backtest=baseline, backtest_segment='validation', warning=reason is not None,
                          warning_reason=reason)
        return {'mode': self.mode, 'runs': reports}

    def _report(self, connection, lane: dict) -> dict:
        run_id = lane['run_id']
        initial = lane['config']['initial_cash_usd']
        state = lane['state'] or {}
        params = {'source': self.mode, 'run': run_id, 'cursor_time': lane['latest_at'],
                  'cursor_id': lane['last_snapshot_id']}
        # Keep all report fields on the same committed checkpoint even if a worker advances during reads.
        selection = '''WHERE source = %(source)s AND run_id = %(run)s
            AND (event_at, snapshot_id) <= (%(cursor_time)s::timestamptz, %(cursor_id)s::bigint)'''
        equity = [{'timestamp': lane['started_at'].isoformat(), 'equity_usd': initial}]
        equity.extend({'timestamp': row['event_at'].isoformat(), 'equity_usd': row['equity_usd']} for row in connection.execute(
            f'''SELECT event_at, equity_usd FROM forward_equity {selection}
                ORDER BY event_at, snapshot_id''', params,
        ))
        outcomes = [row['payload'] for row in connection.execute(
            f'''SELECT payload FROM forward_events {selection} AND event_type = 'outcome'
                ORDER BY event_at, snapshot_id, event_index''', params,
        )]
        counts = {row['event_type']: row['count'] for row in connection.execute(
            f'SELECT event_type, count(*) AS count FROM forward_events {selection} GROUP BY event_type', params,
        )}
        return {
            'run_id': run_id,
            'strategy_id': lane['strategy_id'],
            'strategy_version': lane['strategy_version'],
            'strategy_name': lane['config']['name'],
            'model_version': lane['model_version'],
            'enabled': lane['enabled'],
            'started_at': lane['started_at'].isoformat(),
            'end_at': lane['end_at'].isoformat() if lane['end_at'] else None,
            'latest_at': lane['latest_at'].isoformat() if lane['latest_at'] else None,
            'last_snapshot_id': lane['last_snapshot_id'],
            'metrics': summarize(initial, equity, outcomes),
            'equity_curve': display_points(equity),
            'recent_outcomes': outcomes[-30:],
            'activity': {'signals': counts.get('signal', 0), **{key: counts.get(key, 0) for key in EVENT_TYPES[1:]}},
            'open_positions': len(state.get('positions', {})),
            'pending_orders': len(state.get('orders', {})),
            'cash_usd': state.get('cash_usd', initial),
            'costs': state.get('costs', {}),
        }

    def calendar(self, run_id: str, month: date) -> dict | None:
        month_start = datetime(month.year, month.month, 1, tzinfo=UTC)
        day_count = monthrange(month.year, month.month)[1]
        month_end = month_start + timedelta(days=day_count)
        with self.db.connect() as connection:
            lane = connection.execute(
                '''SELECT started_at, end_at, latest_at, last_snapshot_id FROM forward_runs
                   WHERE source = %s AND run_id = %s''', (self.mode, run_id),
            ).fetchone()
            if lane is None:
                return None
            cutoff = lane['end_at'] or (datetime.now(UTC) if self.mode == 'live' else
                                       max(lane['started_at'], lane['latest_at'] or lane['started_at']) + timedelta(microseconds=1))
            params = {
                'source': self.mode, 'run': run_id, 'start': month_start, 'end': month_end,
                'lane_start': lane['started_at'], 'cursor_time': lane['latest_at'], 'cursor_id': lane['last_snapshot_id'],
            }
            observations = {row.pop('day'): row for row in connection.execute(
                '''SELECT (available_at AT TIME ZONE 'UTC')::date AS day, count(*) AS snapshots,
                          count(*) FILTER (WHERE price_usd > 0 AND liquidity_usd > 0) AS priced_snapshots,
                          min(available_at) AS first_seen_at, max(available_at) AS last_seen_at
                   FROM token_snapshots WHERE source = %(source)s AND available_at > %(lane_start)s
                     AND available_at >= %(start)s AND available_at < %(end)s
                     AND (available_at, id) <= (%(cursor_time)s::timestamptz, %(cursor_id)s::bigint)
                   GROUP BY 1''', params,
            )}
            activity = {row.pop('day'): row for row in connection.execute(
                '''SELECT (event_at AT TIME ZONE 'UTC')::date AS day, count(*) AS events,
                          count(*) FILTER (WHERE event_type = 'signal') AS signals,
                          count(*) FILTER (WHERE event_type = 'filled') AS fills,
                          count(*) FILTER (WHERE event_type = 'failed') AS failures,
                          count(*) FILTER (WHERE event_type = 'blocked') AS blocked,
                          count(*) FILTER (WHERE event_type = 'cancelled') AS cancelled,
                          count(*) FILTER (WHERE event_type = 'outcome') AS settled_trades,
                          count(*) FILTER (WHERE event_type = 'outcome' AND (payload->>'pnl_usd')::float8 > 0) AS winners,
                          count(*) FILTER (WHERE event_type = 'outcome' AND (payload->>'pnl_usd')::float8 < 0) AS losers,
                          sum((payload->>'pnl_usd')::float8) FILTER (WHERE event_type = 'outcome') AS settled_pnl_usd,
                          sum((payload->>'dex_fee_usd')::float8) FILTER (WHERE event_type = 'filled') AS dex_fees_usd,
                          sum((payload->>'slippage_usd')::float8) FILTER (WHERE event_type = 'filled') AS slippage_usd,
                          sum((payload->>'priority_fee_usd')::float8) FILTER (WHERE event_type IN ('filled', 'failed')) AS priority_fees_usd,
                          sum((payload->>'priority_fee_usd')::float8) FILTER (WHERE event_type = 'failed') AS failed_priority_fees_usd,
                          sum((payload->>'priority_fee_usd')::float8) FILTER (WHERE event_type = 'failed' AND payload->>'side' = 'buy') AS failed_entry_fees_usd
                   FROM forward_events WHERE source = %(source)s AND run_id = %(run)s
                     AND event_at >= %(start)s AND event_at < %(end)s
                     AND (event_at, snapshot_id) <= (%(cursor_time)s::timestamptz, %(cursor_id)s::bigint)
                   GROUP BY 1''', params,
            )}
            gross = {row['day']: row for row in connection.execute(
                '''WITH attributed AS (
                       SELECT (settled.event_at AT TIME ZONE 'UTC')::date AS day,
                              ((CASE WHEN settled.payload->>'reason' = 'confirmed_pool_loss' THEN 0
                                     ELSE (exit.payload->>'mid_price_usd')::float8 END)
                               - (entry.payload->>'mid_price_usd')::float8)
                                  * (settled.payload->>'quantity')::float8 AS gross_usd
                       FROM forward_events settled
                       JOIN forward_events entry ON entry.source = settled.source AND entry.run_id = settled.run_id
                         AND entry.event_type = 'filled' AND entry.payload->>'order_id' = settled.payload->>'entry_order_id'
                       LEFT JOIN forward_events exit ON exit.source = settled.source AND exit.run_id = settled.run_id
                         AND exit.snapshot_id = settled.snapshot_id AND exit.event_type = 'filled'
                         AND exit.payload->>'order_id' = settled.payload->>'order_id'
                       WHERE settled.source = %(source)s AND settled.run_id = %(run)s AND settled.event_type = 'outcome'
                         AND settled.event_at >= %(start)s AND settled.event_at < %(end)s
                         AND (settled.event_at, settled.snapshot_id) <= (%(cursor_time)s::timestamptz, %(cursor_id)s::bigint)
                   ) SELECT day, sum(gross_usd) AS gross_settled_usd, count(gross_usd) AS gross_attributed_trades
                     FROM attributed GROUP BY day''', params,
            )}
            positions = list(connection.execute(
                '''SELECT e.event_at AS opened_at, e.payload->>'symbol' AS symbol, e.payload->>'mint' AS mint,
                          e.payload->>'order_id' AS entry_order_id, (e.payload->>'quantity')::float8 AS quantity,
                          (e.payload->>'settlement_usd')::float8 AS entry_cost_usd, close.closed_at
                   FROM forward_events e
                   LEFT JOIN LATERAL (
                       SELECT x.event_at AS closed_at FROM forward_events x
                       WHERE x.source = e.source AND x.run_id = e.run_id AND x.event_type = 'outcome'
                         AND x.payload->>'entry_order_id' = e.payload->>'order_id'
                         AND (x.event_at, x.snapshot_id) <= (%(cursor_time)s::timestamptz, %(cursor_id)s::bigint)
                       ORDER BY x.event_at LIMIT 1
                   ) close ON true
                   WHERE e.source = %(source)s AND e.run_id = %(run)s AND e.event_type = 'filled' AND e.payload->>'side' = 'buy'
                     AND e.event_at < %(end)s AND (e.event_at, e.snapshot_id) <= (%(cursor_time)s::timestamptz, %(cursor_id)s::bigint)
                     AND (close.closed_at IS NULL OR close.closed_at >= %(start)s)
                   ORDER BY e.event_at, e.snapshot_id''', params,
            ))

        days = []
        for offset in range(day_count):
            day_start = month_start + timedelta(days=offset)
            day = day_start.date()
            evidence = observations.get(day, {})
            events = activity.get(day, {})
            usable = bool(evidence.get('priced_snapshots') or events.get('events'))
            if usable:
                status = 'traded' if events.get('settled_trades') else 'no_trades'
            else:
                status = 'outside_run' if day_start + timedelta(days=1) <= lane['started_at'] or day_start >= cutoff else 'missing'
            settled_pnl = events.get('settled_pnl_usd') or 0.0
            failed_entry_fees = events.get('failed_entry_fees_usd') or 0.0
            last_seen = evidence.get('last_seen_at')
            open_positions = [
                {key: value for key, value in position.items() if key != 'closed_at'} for position in positions
                if last_seen and position['opened_at'] <= last_seen
                and (position['closed_at'] is None or position['closed_at'] > last_seen)
            ]
            days.append({
                'date': day.isoformat(), 'status': status,
                'snapshots': evidence.get('snapshots', 0), 'priced_snapshots': evidence.get('priced_snapshots', 0),
                'first_seen_at': evidence.get('first_seen_at'), 'last_seen_at': evidence.get('last_seen_at'),
                'open_positions': open_positions,
                **{key: events.get(key, 0) for key in ('events', 'signals', 'fills', 'failures', 'blocked', 'cancelled', 'settled_trades', 'winners', 'losers')},
                'settled_pnl_usd': settled_pnl if usable else None,
                'net_realized_usd': settled_pnl - failed_entry_fees if usable else None,
                'gross_settled_usd': gross.get(day, {}).get('gross_settled_usd'),
                'gross_attributed_trades': gross.get(day, {}).get('gross_attributed_trades', 0),
                **{key: events.get(key) or 0.0 for key in ('dex_fees_usd', 'slippage_usd', 'priority_fees_usd', 'failed_priority_fees_usd', 'failed_entry_fees_usd')},
            })
        return {'mode': self.mode, 'run_id': run_id, 'month': month_start.strftime('%Y-%m'), 'days': days}

    def trade_log(
        self, *, limit: int = 100, offset: int = 0, event_type: str | None = None, strategy_id: str | None = None,
        run_id: str | None = None, day: date | None = None,
    ) -> dict:
        day_start = datetime.combine(day, time.min, tzinfo=UTC) if day else None
        params = {'source': self.mode, 'event_type': event_type, 'strategy_id': strategy_id,
                  'run_id': run_id, 'start': day_start, 'end': day_start + timedelta(days=1) if day_start else None,
                  'limit': limit, 'offset': offset}
        selection = '''FROM forward_events e JOIN forward_runs r USING (source, run_id)
            WHERE e.source = %(source)s
              AND (%(event_type)s::text IS NULL OR e.event_type = %(event_type)s)
              AND (%(strategy_id)s::text IS NULL OR r.strategy_id = %(strategy_id)s)
              AND (%(run_id)s::text IS NULL OR e.run_id = %(run_id)s)
              AND (%(start)s::timestamptz IS NULL OR e.event_at >= %(start)s)
              AND (%(end)s::timestamptz IS NULL OR e.event_at < %(end)s)'''
        with self.db.connect() as connection:
            total = connection.execute(f'SELECT count(*) AS count {selection}', params).fetchone()['count']
            rows = connection.execute(
                f'''SELECT e.payload, e.run_id, r.strategy_id, r.strategy_version, r.config->>'name' AS strategy_name,
                           r.model_version,
                           (SELECT price_usd FROM token_snapshots WHERE id = (e.payload->>'signal_snapshot_id')::bigint) AS signal_price_usd,
                           (SELECT observed_at FROM token_snapshots WHERE id = e.snapshot_id) AS observed_at {selection}
                    ORDER BY e.event_at DESC, e.snapshot_id DESC, e.event_index DESC, e.run_id
                    LIMIT %(limit)s OFFSET %(offset)s''', params,
            )
            events = []
            for row in rows:
                payload = row.pop('payload')
                signal_price = row.pop('signal_price_usd')
                if signal_price is not None:
                    payload['signal_price_usd'] = signal_price
                events.append({**payload, **row})
        return {'mode': self.mode, 'total': total, 'events': events}


def _underperformance(baseline: dict | None, actual: dict) -> str | None:
    if not baseline or not baseline['trade_count'] or not actual['trade_count']:
        return None
    expected = baseline['average_trade_usd']
    observed = actual['average_trade_usd']
    if expected - observed >= max(5.0, abs(expected) / 2):
        return 'Average net paper trade is materially below the validation backtest.'
    return None
