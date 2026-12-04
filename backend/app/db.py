from collections.abc import Iterable
from dataclasses import asdict
from datetime import datetime

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from redis import Redis

from .tokens import Snapshot

SNAPSHOT_STREAM = 'token-snapshots'

SCHEMA = '''
CREATE TABLE IF NOT EXISTS tokens (
    source text NOT NULL CHECK (source IN ('live', 'demo')),
    mint text NOT NULL,
    first_seen_at timestamptz NOT NULL,
    PRIMARY KEY (source, mint)
);
CREATE TABLE IF NOT EXISTS token_pools (
    source text NOT NULL,
    mint text NOT NULL,
    pool text NOT NULL,
    first_seen_at timestamptz NOT NULL,
    PRIMARY KEY (source, mint, pool),
    FOREIGN KEY (source, mint) REFERENCES tokens (source, mint)
);
CREATE TABLE IF NOT EXISTS token_snapshots (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source text NOT NULL,
    mint text NOT NULL,
    pool text NOT NULL,
    observed_at timestamptz NOT NULL,
    first_pool_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL,
    available_at timestamptz GENERATED ALWAYS AS (GREATEST(observed_at, recorded_at)) STORED,
    symbol text NOT NULL,
    name text NOT NULL,
    price_usd double precision,
    liquidity_usd double precision,
    volume_24h_usd double precision,
    volume_1h_usd double precision,
    price_change_5m_pct double precision,
    holder_count bigint,
    top_holder_pct double precision,
    mint_authority_revoked boolean,
    freeze_authority_revoked boolean,
    honeypot text NOT NULL CHECK (honeypot IN ('pass', 'fail', 'unknown')),
    status text NOT NULL CHECK (status IN ('active', 'inactive', 'rugged', 'unknown')),
    venue text,
    market_url text,
    sell_count_5m bigint,
    provenance jsonb NOT NULL,
    FOREIGN KEY (source, mint, pool) REFERENCES token_pools (source, mint, pool),
    UNIQUE (source, mint, pool, observed_at)
);
CREATE INDEX IF NOT EXISTS token_snapshots_source_time_idx
    ON token_snapshots (source, available_at, id);
CREATE INDEX IF NOT EXISTS token_snapshots_latest_idx
    ON token_snapshots (source, mint, available_at DESC, id DESC);
CREATE TABLE IF NOT EXISTS snapshot_outbox (
    snapshot_id bigint PRIMARY KEY REFERENCES token_snapshots (id),
    published_at timestamptz
);
CREATE INDEX IF NOT EXISTS snapshot_outbox_pending_idx
    ON snapshot_outbox (snapshot_id) WHERE published_at IS NULL;
'''

SNAPSHOT_FIELDS = tuple(name for name in Snapshot.__dataclass_fields__ if name != 'id')
READ_FIELDS = ', '.join((*SNAPSHOT_FIELDS, 'id'))
INSERT_FIELDS = ', '.join(SNAPSHOT_FIELDS)
INSERT_VALUES = ', '.join(
    f'%({name})s' if name != 'recorded_at'
    else "CASE WHEN %(source)s = 'demo' THEN COALESCE(%(recorded_at)s, clock_timestamp()) ELSE clock_timestamp() END"
    for name in SNAPSHOT_FIELDS
)
INSERT_SNAPSHOTS = f'''
    INSERT INTO token_snapshots ({INSERT_FIELDS})
    VALUES ({INSERT_VALUES})
    ON CONFLICT (source, mint, pool, observed_at) DO NOTHING
    RETURNING id
'''
INSERT_LIVE_SNAPSHOTS = f'''
    WITH inserted AS ({INSERT_SNAPSHOTS})
    INSERT INTO snapshot_outbox (snapshot_id) SELECT id FROM inserted
'''


class Database:
    def __init__(self, url: str):
        self.url = url

    def connect(self):
        return psycopg.connect(self.url, row_factory=dict_row, connect_timeout=5)

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.execute('SELECT pg_advisory_xact_lock(3043081)')
            connection.execute(SCHEMA)

    def store_snapshots(self, snapshots: Iterable[Snapshot], *, enqueue: bool = True) -> int:
        entries = sorted(snapshots, key=lambda row: row.available_at)
        if not entries:
            return 0
        tokens: dict[tuple[str, str], datetime] = {}
        pools: dict[tuple[str, str, str], datetime] = {}
        queued = []
        replay = []
        for snapshot in entries:
            if snapshot.observed_at.utcoffset() is None or snapshot.first_pool_at.utcoffset() is None:
                raise ValueError('Snapshot timestamps must carry a timezone')
            tokens.setdefault((snapshot.source, snapshot.mint), snapshot.available_at)
            pools.setdefault((snapshot.source, snapshot.mint, snapshot.pool), snapshot.available_at)
            values = asdict(snapshot)
            values['provenance'] = Jsonb(snapshot.provenance)
            (queued if enqueue and snapshot.source == 'live' else replay).append(values)
        with self.connect() as connection, connection.cursor() as cursor:
            connection.execute('SELECT pg_advisory_xact_lock(3043082)')
            cursor.executemany(
                'INSERT INTO tokens VALUES (%s, %s, %s) ON CONFLICT DO NOTHING',
                [(*key, seen) for key, seen in tokens.items()],
            )
            cursor.executemany(
                'INSERT INTO token_pools VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING',
                [(*key, seen) for key, seen in pools.items()],
            )
            count = 0
            if queued:
                cursor.executemany(INSERT_LIVE_SNAPSHOTS, queued)
                count += cursor.rowcount
            if replay:
                cursor.executemany(INSERT_SNAPSHOTS, replay)
                count += cursor.rowcount
            return count

    def snapshots(
        self, start: datetime | None = None, end: datetime | None = None, source: str | None = None,
    ) -> list[Snapshot]:
        with self.connect() as connection:
            rows = connection.execute(
                f'''SELECT {READ_FIELDS} FROM token_snapshots
                    WHERE (%(source)s::text IS NULL OR source = %(source)s)
                      AND (%(start)s::timestamptz IS NULL OR available_at >= %(start)s)
                      AND (%(end)s::timestamptz IS NULL OR available_at < %(end)s)
                    ORDER BY available_at, id''',
                {'source': source, 'start': start, 'end': end},
            ).fetchall()
        return [Snapshot(**row) for row in rows]

    def latest_tokens(
        self, source: str | None = None, limit: int | None = None, *, oldest_first: bool = False,
    ) -> list[Snapshot]:
        direction = 'ASC' if oldest_first else 'DESC'
        with self.connect() as connection:
            rows = connection.execute(
                f'''SELECT {READ_FIELDS} FROM (
                        SELECT DISTINCT ON (source, mint) * FROM token_snapshots
                        WHERE (%(source)s::text IS NULL OR source = %(source)s)
                        ORDER BY source, mint, available_at DESC, id DESC
                    ) AS latest
                    ORDER BY available_at {direction}, id {direction} LIMIT %(limit)s''',
                {'source': source, 'limit': limit},
            ).fetchall()
        return [Snapshot(**row) for row in rows]

    def load_snapshot(self, snapshot_id: int) -> Snapshot | None:
        with self.connect() as connection:
            row = connection.execute(
                f'SELECT {READ_FIELDS} FROM token_snapshots WHERE id = %s', (snapshot_id,),
            ).fetchone()
        return Snapshot(**row) if row else None

    def latest_tokens_for_mints(
        self, mints: Iterable[str], source: str = 'live', limit: int | None = None,
    ) -> list[Snapshot]:
        addresses = list(dict.fromkeys(mints))
        if not addresses:
            return []
        with self.connect() as connection:
            rows = connection.execute(
                f'''SELECT {READ_FIELDS} FROM (
                        SELECT DISTINCT ON (mint) * FROM token_snapshots
                        WHERE source = %(source)s AND mint = ANY(%(addresses)s)
                        ORDER BY mint, available_at DESC, id DESC
                    ) AS latest
                    ORDER BY available_at, id LIMIT %(limit)s''',
                {'source': source, 'addresses': addresses, 'limit': limit},
            ).fetchall()
        return [Snapshot(**row) for row in rows]

    def tracked_mints(self, source: str = 'live', limit: int | None = None) -> list[str]:
        return [row.mint for row in self.latest_tokens(source, limit, oldest_first=True)]

    def publish_outbox(self, client: Redis, limit: int = 500) -> int:
        # Commit only after XADD succeeds. A crash between them may repeat snapshot_id.
        with self.connect() as connection:
            lock = connection.execute('SELECT pg_try_advisory_xact_lock(3043083) AS acquired').fetchone()
            if not lock['acquired']:
                return 0
            rows = connection.execute(
                '''SELECT o.snapshot_id, s.source, s.mint
                   FROM snapshot_outbox o JOIN token_snapshots s ON s.id = o.snapshot_id
                   WHERE o.published_at IS NULL ORDER BY o.snapshot_id LIMIT %s''',
                (limit,),
            ).fetchall()
            if rows:
                with client.pipeline(transaction=True) as pipeline:
                    for row in rows:
                        pipeline.xadd(SNAPSHOT_STREAM, row)
                    pipeline.execute()
                connection.execute(
                    'UPDATE snapshot_outbox SET published_at = clock_timestamp() WHERE snapshot_id = ANY(%s)',
                    ([row['snapshot_id'] for row in rows],),
                )
        return len(rows)
