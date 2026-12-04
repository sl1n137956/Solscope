from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Literal


@dataclass(frozen=True, kw_only=True)
class Snapshot:
    mint: str
    symbol: str
    name: str
    pool: str
    observed_at: datetime
    first_pool_at: datetime
    recorded_at: datetime | None = None
    price_usd: float | None = None
    liquidity_usd: float | None = None
    volume_24h_usd: float | None = None
    volume_1h_usd: float | None = None
    price_change_5m_pct: float | None = None
    holder_count: int | None = None
    top_holder_pct: float | None = None
    mint_authority_revoked: bool | None = None
    freeze_authority_revoked: bool | None = None
    honeypot: Literal['pass', 'fail', 'unknown'] = 'unknown'
    status: Literal['active', 'inactive', 'rugged', 'unknown'] = 'unknown'
    source: Literal['live', 'demo'] = 'live'
    venue: str | None = None
    market_url: str | None = None
    sell_count_5m: int | None = None
    provenance: dict[str, Any] = field(default_factory=dict)
    id: int | None = None

    @property
    def available_at(self) -> datetime:
        return max(self.observed_at, self.recorded_at or self.observed_at)

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        for key in ('observed_at', 'first_pool_at', 'recorded_at'):
            if payload[key] is not None:
                payload[key] = payload[key].isoformat()
        payload['available_at'] = self.available_at.isoformat()
        return payload
