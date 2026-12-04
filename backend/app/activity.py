"""Bounded public swap tape for selected trending Solana pools."""
from datetime import UTC, datetime, timedelta
from threading import Lock
from time import monotonic

from .collector import GECKO, _address, _date, _number, _object, _records


class MarketTape:
    def __init__(self):
        self.lock = Lock()
        self.pools = []
        self.trades = {}
        self.updated = None
        self.next_poll = 0
        self.next_discovery = 0
        self.cursor = 0

    def read(self):
        with self.lock:
            if monotonic() >= self.next_poll:
                self._poll()
            now = datetime.now(UTC)
            return {
                'provider': 'GeckoTerminal', 'updated_at': self.updated,
                'stale': not self.updated or now - self.updated > timedelta(seconds=90),
                'trades': sorted(self.trades.values(), key=lambda row: row['timestamp'], reverse=True)[:50],
            }

    def _poll(self):
        import httpx

        discover = monotonic() >= self.next_discovery or not self.pools
        self.next_poll = monotonic() + 30
        try:
            with httpx.Client(timeout=5, headers={'Accept':'application/json;version=20230203'}) as client:
                if discover:
                    response = client.get(f'{GECKO}/trending_pools')
                    response.raise_for_status()
                    pools = []
                    for item in _records(response.json().get('data')):
                        data = _object(item.get('attributes'))
                        pool = _address(data.get('address'))
                        if pool:
                            pools.append((pool, str(data.get('name', 'Unknown')).split(' / ')[0][:32]))
                    if pools:
                        self.pools = pools[:4]
                    self.next_discovery = monotonic() + 180
                    if not self.pools:
                        return
                pool, symbol = self.pools[self.cursor % len(self.pools)]
                self.cursor += 1
                response = client.get(f'{GECKO}/pools/{pool}/trades')
                response.raise_for_status()
                for item in _records(response.json().get('data')):
                    trade = _object(item.get('attributes'))
                    side = trade.get('kind')
                    stamp = _date(trade.get('block_timestamp'))
                    if side not in ('buy', 'sell') or not stamp or not isinstance(item.get('id'), str):
                        continue
                    self.trades[item['id']] = {
                        'id': item['id'], 'timestamp': stamp, 'side': side, 'symbol': symbol,
                        'pool': pool, 'tx_hash': trade.get('tx_hash') or '',
                        'volume_usd': _number(trade.get('volume_in_usd')),
                        'price_usd': _number(trade.get('price_to_in_usd' if side == 'buy' else 'price_from_in_usd')),
                    }
                self.updated = datetime.now(UTC)
                self.trades = {row['id']: row for row in sorted(
                    self.trades.values(), key=lambda row: row['timestamp'], reverse=True,
                )[:250] if row['timestamp'] >= self.updated - timedelta(hours=24)}
        except httpx.HTTPStatusError as error:
            retry = _number(error.response.headers.get('Retry-After'))
            self.next_poll = monotonic() + max(30, min(180, retry)) if retry is not None else monotonic() + 40
        except (httpx.HTTPError, ValueError, AttributeError):
            self.next_poll = monotonic() + 40


tape = MarketTape()
