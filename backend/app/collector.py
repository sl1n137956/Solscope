from collections.abc import Callable, Iterable, Iterator
from datetime import datetime, timezone
import logging
from math import isfinite
import re
from time import monotonic, sleep, time
from typing import Any, Literal

import httpx

from .db import Database
from .tokens import Snapshot

JUPITER = 'https://api.jup.ag/tokens/v2'
GECKO = 'https://api.geckoterminal.com/api/v2/networks/solana'
SOLANA_RPC = 'https://api.mainnet-beta.solana.com'
SPL = 'TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA'
SPL_2022 = 'TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb'
BENIGN_MINT_EXTENSIONS = {'metadataPointer', 'tokenMetadata', 'groupPointer', 'groupMemberPointer',
                          'tokenGroup', 'tokenGroupMember'}
ADDRESS = re.compile(r'^[1-9A-HJ-NP-Za-km-z]{32,44}$')
LOG = logging.getLogger(__name__)


def _address(value: Any) -> str | None:
    return value if isinstance(value, str) and ADDRESS.fullmatch(value) else None


def _object(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _records(value: Any) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _number(value: Any, *, minimum: float | None = 0, maximum: float | None = None) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not isfinite(number) or (minimum is not None and number < minimum):
        return None
    if maximum is not None and number > maximum:
        return None
    return number


def _count(value: Any) -> int | None:
    number = _number(value, maximum=1_000_000_000_000)
    return int(number) if number is not None and number.is_integer() else None


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _date(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
        except ValueError:
            return None
        if stamp.utcoffset() is not None:
            return stamp.astimezone(timezone.utc)
    return None


def _chunks(addresses: list[str], size: int) -> Iterator[list[str]]:
    for start in range(0, len(addresses), size):
        yield addresses[start:start + size]


def _gecko_link(row: dict, name: str) -> str:
    relationship = _object(_object(row.get('relationships')).get(name))
    value = _object(relationship.get('data')).get('id')
    return value if isinstance(value, str) else ''


def _jupiter_pool(token: dict) -> str | None:
    return _address(_object(token.get('firstPool')).get('id'))


def _gecko_pool(row: dict) -> str | None:
    return _address(_object(row.get('attributes')).get('address'))


def _gecko_mint(row: dict) -> str | None:
    return _address(_gecko_link(row, 'base_token').removeprefix('solana_'))


def _label(value: Any, fallback: str, max_length: int) -> str:
    if isinstance(value, str):
        return value.replace('\0', '').strip()[:max_length] or fallback
    return fallback


def _pinned(snapshot: Snapshot | None) -> bool:
    return bool(snapshot and (snapshot.provenance.get('pool_pinned') or snapshot.provenance.get('market')))


def _selected_pool(mint: str, token: dict, market: dict, previous: Snapshot | None) -> str:
    return _gecko_pool(market) or (previous.pool if previous else _jupiter_pool(token)) or mint


def _positive_amount(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value <= 0:
        return None
    return float(value)


def _carried_positive_liquidity(previous: Snapshot | None, pool: str) -> float | None:
    """Liquidity already known for this pool. Later snapshots are not consulted."""
    if previous is None or previous.pool != pool:
        return None
    current = _positive_amount(previous.liquidity_usd)
    if current is not None:
        return current
    return _positive_amount(previous.provenance.get('last_positive_liquidity_usd'))


def _pool_status(
    price: float | None, liquidity: float | None, prior_positive: float | None,
) -> tuple[Literal['active', 'inactive', 'rugged', 'unknown'], str]:
    if price is not None and price > 0 and liquidity is not None and liquidity > 0:
        return 'active', 'positive_reserves'
    # A parsed reserve of exactly zero is an observation. A missing reserve is not.
    if liquidity == 0:
        if prior_positive is not None:
            return 'rugged', 'drained_after_positive_reserves'
        return 'inactive', 'zero_reserves_without_prior_liquidity'
    if liquidity is not None and liquidity > 0:
        return 'unknown', 'reserves_present_without_positive_price'
    return 'unknown', 'reserves_not_observed'


def _mint_risk(rpc: dict, audit: dict) -> tuple[bool | None, bool | None, Literal['pass', 'fail', 'unknown']]:
    data = _object(rpc.get('data'))
    parsed = _object(data.get('parsed'))
    info = _object(parsed.get('info'))
    parsed_mint = parsed.get('type') == 'mint' and info.get('isInitialized') is True
    if parsed_mint and 'mintAuthority' in info:
        mint_revoked = info['mintAuthority'] is None
    else:
        mint_revoked = _bool(audit.get('mintAuthorityDisabled'))
    if parsed_mint and 'freezeAuthority' in info:
        freeze_revoked = info['freezeAuthority'] is None
    else:
        freeze_revoked = _bool(audit.get('freezeAuthorityDisabled'))
    if 'isSus' in audit or mint_revoked is False or freeze_revoked is False:
        return mint_revoked, freeze_revoked, 'fail'
    if not parsed_mint or 'mintAuthority' not in info or 'freezeAuthority' not in info:
        return mint_revoked, freeze_revoked, 'unknown'
    owner = rpc.get('owner')
    if owner == SPL:
        return mint_revoked, freeze_revoked, 'pass'
    if owner == SPL_2022:
        extensions = info.get('extensions', [])
        if isinstance(extensions, list) and all(
            _object(item).get('extension') in BENIGN_MINT_EXTENSIONS for item in extensions
        ):
            return mint_revoked, freeze_revoked, 'pass'
        return mint_revoked, freeze_revoked, 'fail'
    return mint_revoked, freeze_revoked, 'unknown'


def _snapshot(
    mint: str,
    observed_at: datetime,
    token: dict,
    gecko_metadata: dict,
    market: dict,
    rpc: dict,
    previous: Snapshot | None,
    *,
    prior_positive_liquidity: float | None = None,
) -> Snapshot:
    price_data = _object(market.get('attributes'))
    jup_first = _date(_object(token.get('firstPool')).get('createdAt'))
    observed_first = _date(price_data.get('pool_created_at'))
    prior_first = previous.first_pool_at if previous is not None else None
    first_pool_at = min((stamp for stamp in (jup_first, observed_first, prior_first) if stamp), default=observed_at)
    pool = _selected_pool(mint, token, market, previous)
    mint_revoked, freeze_revoked, risk = _mint_risk(rpc, _object(token.get('audit')))
    liquidity = _number(price_data.get('reserve_in_usd'))
    price = _number(price_data.get('base_token_price_usd'))
    prior_positive = _carried_positive_liquidity(previous, pool)
    if prior_positive is None:
        prior_positive = _positive_amount(prior_positive_liquidity)
    status, status_basis = _pool_status(price, liquidity, prior_positive)
    last_positive = float(liquidity) if liquidity is not None and liquidity > 0 else prior_positive
    volume = _object(price_data.get('volume_usd'))
    transactions = _object(_object(price_data.get('transactions')).get('m5'))
    sells = _count(transactions.get('sells'))
    sellers = _count(transactions.get('sellers'))
    pool_pinned = bool(market) or _pinned(previous)
    if risk == 'pass' and (status != 'active' or not token or not sells or sellers is None or sellers < 2):
        risk = 'unknown'
    jupiter_price = _number(token.get('usdPrice')) if not pool_pinned else None
    return Snapshot(
        mint=mint,
        name=_label(token.get('name') or gecko_metadata.get('name'), previous.name if previous else mint[:8], 128),
        symbol=_label(token.get('symbol') or gecko_metadata.get('symbol'), previous.symbol if previous else mint[:5], 24),
        pool=pool,
        first_pool_at=first_pool_at,
        observed_at=observed_at,
        price_usd=price if price is not None else jupiter_price,
        liquidity_usd=liquidity,
        volume_24h_usd=_number(volume.get('h24')),
        volume_1h_usd=_number(volume.get('h1')),
        price_change_5m_pct=_number(_object(price_data.get('price_change_percentage')).get('m5'), minimum=None),
        holder_count=_count(token.get('holderCount')),
        top_holder_pct=_number(_object(token.get('audit')).get('topHoldersPercentage'), maximum=100),
        mint_authority_revoked=mint_revoked,
        freeze_authority_revoked=freeze_revoked,
        honeypot=risk,
        status=status,
        venue=_gecko_link(market, 'dex') or (previous.venue if previous and previous.pool == pool else None),
        market_url=f'https://www.geckoterminal.com/solana/pools/{pool}' if pool_pinned else None,
        sell_count_5m=sells,
        provenance={
            'token_metadata': 'jupiter' if token else None,
            'market': 'geckoterminal' if market else None,
            'mark_price': 'geckoterminal' if price is not None else 'jupiter' if jupiter_price is not None else None,
            'mint_account': 'solana' if rpc else None,
            'pool_pinned': pool_pinned,
            'age_basis': 'earliest_observed_pool_or_discovery',
            'risk_method': 'mint_controls_and_observed_pool_sells',
            'pool_fee_pct': _number(price_data.get('pool_fee_percentage'), maximum=100),
            'status_basis': status_basis,
            'last_positive_liquidity_usd': last_positive,
            'prior_positive_liquidity_usd': prior_positive if status == 'rugged' else None,
        },
    )


class Collector:
    def __init__(
        self,
        db: Database,
        api_key: str | None = None,
        *,
        client: httpx.Client | None = None,
        rpc_url: str = SOLANA_RPC,
        track_limit: int = 45,
        priority_mints: Callable[[], Iterable[str]] | None = None,
    ):
        self.db = db
        self.api_key = api_key
        self.http = client or httpx.Client(timeout=8.0)
        self.rpc_url = rpc_url
        self.track_limit = max(1, min(track_limit, 60))
        self.priority_mints = priority_mints
        self.next_jupiter = 0.0
        self.next_gecko = 0.0
        self.last_discovery = -60.0

    def close(self) -> None:
        self.http.close()

    def _request(self, method: str, url: str, provider: str, **kwargs) -> dict | list | None:
        try:
            response = self.http.request(method, url, **kwargs)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as error:
            status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else type(error).__name__
            LOG.warning('%s data request incomplete (%s)', provider, status)
            if status == 429 and provider in {'jupiter', 'geckoterminal'}:
                # Respect provider cooldowns without blocking the storage/queue worker.
                target = 'next_jupiter' if provider == 'jupiter' else 'next_gecko'
                reset = _number(error.response.headers.get('x-ratelimit-reset'))
                retry = _number(error.response.headers.get('retry-after'))
                wait = retry if retry is not None else max(1.0, reset - time()) if reset is not None else 60.0
                setattr(self, target, monotonic() + wait)
            return None

    def _jupiter(self, route: str, **params) -> list[dict]:
        due = self.next_jupiter - monotonic()
        if due > 5:
            return []
        if due > 0:
            sleep(due)
        self.next_jupiter = monotonic() + (1.05 if self.api_key else 2.05)
        headers = {'x-api-key': self.api_key} if self.api_key else {}
        return _records(self._request('GET', f'{JUPITER}/{route}', 'jupiter', headers=headers, params=params))

    def _gecko(self, route: str, **params) -> dict:
        due = self.next_gecko - monotonic()
        if due > 7:
            return {}
        if due > 0:
            sleep(due)
        self.next_gecko = monotonic() + 6.2
        headers = {'Accept': 'application/json;version=20230203'}
        return _object(self._request('GET', f'{GECKO}/{route}', 'geckoterminal', headers=headers, params=params))

    def _mint_accounts(self, mints: list[str]) -> dict[str, dict]:
        accounts = {}
        for batch in _chunks(mints, 100):
            request = {'jsonrpc': '2.0', 'id': 1, 'method': 'getMultipleAccounts',
                       'params': [batch, {'encoding': 'jsonParsed', 'commitment': 'finalized'}]}
            payload = _object(self._request('POST', self.rpc_url, 'solana', json=request))
            values = _object(payload.get('result')).get('value')
            if isinstance(values, list) and len(values) == len(batch):
                accounts.update(zip(batch, map(_object, values), strict=True))
        return accounts

    def collect_once(self) -> int:
        # Give current candidates a fast lane and use the rest of the budget to revisit all retained mints.
        priority_limit = max(1, self.track_limit // 3)
        priority = self.db.latest_tokens_for_mints(self.priority_mints(), limit=priority_limit) if self.priority_mints else []
        hot = self.db.latest_tokens('live', priority_limit)
        cold = self.db.latest_tokens('live', self.track_limit, oldest_first=True)
        previous = {row.mint: row for row in (*priority, *hot, *cold) if _address(row.mint)}
        previous = dict(list(previous.items())[:self.track_limit])
        recent = _by_mint(self._jupiter('recent'))
        discovered = {}
        if monotonic() - self.last_discovery >= 60:
            discovered = self._gecko('new_pools', include='base_token')
            if discovered:
                self.last_discovery = monotonic()
        markets = _records(discovered.get('data'))
        gecko_metadata = {
            _address(_object(row.get('attributes')).get('address')): _object(row.get('attributes'))
            for row in _records(discovered.get('included')) if row.get('type') == 'token'
        }
        gecko_mints = [mint for row in markets if (mint := _gecko_mint(row))]
        to_enrich = list(dict.fromkeys((*gecko_mints, *previous)))
        if to_enrich:
            enriched = _by_mint(self._jupiter('search', query=','.join(to_enrich)))
        else:
            enriched = {}
        jupiter_tokens = {**recent, **enriched}
        mints = list(dict.fromkeys((*recent, *gecko_mints, *previous)))
        if not mints:
            return 0
        gecko_pools = {pool for row in markets if (pool := _gecko_pool(row))}
        wanted_pools = list(dict.fromkeys(
            pool for mint in mints
            if (pool := _target_pool(mint, jupiter_tokens.get(mint, {}), previous.get(mint)))
            and pool not in gecko_pools
        ))
        queried_pools = set()
        for batch in _chunks(wanted_pools, 30):
            response = self._gecko(f"pools/multi/{','.join(batch)}")
            if isinstance(response.get('data'), list):
                queried_pools.update(batch)
                markets.extend(_records(response['data']))
        market_map = _markets_by_mint(markets, previous)
        seen_markets = {mint for row in markets if (mint := _gecko_mint(row))}
        accounts = self._mint_accounts(mints)
        observed_at = datetime.now(timezone.utc)

        def included(mint: str) -> bool:
            # Keep every mint we could observe, including drained pools and quiet revisits.
            return bool(
                mint in jupiter_tokens or mint in seen_markets or accounts.get(mint)
                or (mint in previous and previous[mint].pool in queried_pools)
            )

        rows = (
            self._observed_snapshot(mint, observed_at, jupiter_tokens.get(mint, {}), gecko_metadata.get(mint, {}),
                                    market_map.get(mint, {}), accounts.get(mint, {}), previous.get(mint))
            for mint in mints if included(mint)
        )
        return self.db.store_snapshots(rows)

    def _observed_snapshot(self, mint, observed_at, token, metadata, market, rpc, previous):
        prior = None
        if _number(_object(market.get('attributes')).get('reserve_in_usd')) == 0:
            pool = _selected_pool(mint, token, market, previous)
            # The carried value already lives on the previous snapshot. Ask Postgres only
            # when that chain does not prove the pool once had reserves, so older rows
            # recorded before this classification still count.
            if _carried_positive_liquidity(previous, pool) is None:
                prior = self.db.last_positive_liquidity('live', mint, pool)
        return _snapshot(
            mint, observed_at, token, metadata, market, rpc, previous, prior_positive_liquidity=prior,
        )


def _by_mint(tokens: list[dict]) -> dict[str, dict]:
    return {mint: token for token in tokens if (mint := _address(token.get('id')))}


def _target_pool(mint: str, token: dict, previous: Snapshot | None) -> str | None:
    if previous and (previous.pool != mint or _pinned(previous)):
        return _address(previous.pool)
    pool = _jupiter_pool(token)
    return pool if pool and pool != mint else None


def _markets_by_mint(markets: list[dict], previous: dict[str, Snapshot]) -> dict[str, dict]:
    ranked = {}
    for row in markets:
        mint = _gecko_mint(row)
        pool = _gecko_pool(row)
        if not mint or not pool:
            continue
        prior = previous.get(mint)
        if prior is not None and _pinned(prior) and pool != prior.pool:
            continue
        reserve = _number(_object(row.get('attributes')).get('reserve_in_usd'))
        rank = reserve if reserve is not None else -1.0
        if mint not in ranked or rank > ranked[mint][0]:
            ranked[mint] = (rank, row)
    return {mint: candidate[1] for mint, candidate in ranked.items()}
