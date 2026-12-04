from datetime import UTC, datetime

import httpx

from app.activity import MarketTape


def test_public_activity_deduplicates_and_preserves_trade_side(monkeypatch):
    pool = 'JDr2NLW1FArFFxUGpz39xiz7mfWiVqZd8zgxWD4gHEry'
    stamp = datetime.now(UTC).isoformat()
    calls = []
    def reply(request):
        calls.append(request.url.path)
        if request.url.path.endswith('/trending_pools'):
            return httpx.Response(200, json={'data': [{'attributes': {'address': pool, 'name': 'TEST / SOL'}}]})
        return httpx.Response(200, json={'data': [
            {'id': side, 'attributes': {'kind': side, 'block_timestamp': stamp,
             'volume_in_usd': '12.50', 'price_from_in_usd': '0.01', 'price_to_in_usd': '67'}}
            for side in ('buy', 'sell', 'transfer')
        ]})

    factory = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: factory(transport=httpx.MockTransport(reply), **kwargs))
    tape = MarketTape()
    first = tape.read()
    assert {trade['side'] for trade in first['trades']} == {'buy', 'sell'}
    assert {trade['side']: trade['price_usd'] for trade in first['trades']} == {'sell': 0.01, 'buy': 67}
    assert not first['stale']
    assert tape.read() == first and len(calls) == 2
    tape.next_poll = 0
    assert len(tape.read()['trades']) == 2
