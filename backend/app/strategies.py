"""Validated paper strategy definitions and point-in-time rule evaluation."""

from hashlib import sha256
from math import isfinite
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .tokens import Snapshot


ENGINE_REVISION = "paper-snapshot-v1"
STRATEGY_DIRECTORY = Path(__file__).resolve().parents[1] / "strategies"
Feature = Literal[
    "age_minutes",
    "price_change_5m_pct",
    "liquidity_usd",
    "liquidity_growth_pct",
    "volume_1h_usd",
    "volume_to_liquidity",
    "holder_count",
    "top_holder_pct",
]


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Rule(Config):
    feature: Feature
    op: Literal[">", ">=", "<", "<=", "=="]
    value: float

    def matches(self, features: dict[str, float | None]) -> bool:
        actual = features[self.feature]
        if actual is None or not isfinite(actual):
            return False
        match self.op:
            case ">":
                return actual > self.value
            case ">=":
                return actual >= self.value
            case "<":
                return actual < self.value
            case "<=":
                return actual <= self.value
            case "==":
                return actual == self.value


class Risk(Config):
    min_liquidity_usd: float = Field(default=20_000, ge=20_000)
    min_age_minutes: float = Field(default=15, ge=15)
    max_top_holder_pct: float = Field(default=35, ge=0, le=35)

    def rejection(self, snapshot: Snapshot) -> str | None:
        if snapshot.status != "active":
            return "token_not_active"
        if snapshot.price_usd is None or not isfinite(snapshot.price_usd) or snapshot.price_usd <= 0:
            return "price_unavailable"
        if (snapshot.liquidity_usd is None or not isfinite(snapshot.liquidity_usd)
                or snapshot.liquidity_usd < self.min_liquidity_usd):
            return "liquidity_below_minimum"
        if age_minutes(snapshot) < self.min_age_minutes:
            return "token_age_below_minimum"
        if snapshot.top_holder_pct is None or not 0 <= snapshot.top_holder_pct <= self.max_top_holder_pct:
            return "holder_concentration_over_limit_or_unknown"
        if snapshot.mint_authority_revoked is not True:
            return "mint_authority_active_or_unknown"
        if snapshot.honeypot != "pass":
            return "sellability_check_failed_or_unknown"
        return None


class Costs(Config):
    dex_fee_bps: float = Field(default=30, ge=0, lt=1000)
    base_slippage_bps: float = Field(default=10, ge=0, lt=1000)
    priority_fee_usd: float = Field(default=0.02, gt=0)
    failed_transaction_rate: float = Field(default=0.03, ge=0, le=1)
    failure_seed: int = 113
    fill_delay_seconds: int = Field(default=60, ge=1)
    entry_timeout_minutes: int = Field(default=20, ge=1)
    stale_mark_minutes: int = Field(default=360, gt=0)

    @model_validator(mode="after")
    def valid_delay(self):
        if self.entry_timeout_minutes * 60 <= self.fill_delay_seconds:
            raise ValueError("entry_timeout_minutes must exceed the fill delay")
        return self


class StrategyConfig(Config):
    id: str = Field(pattern=r"^[a-z][a-z0-9-]+$")
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    entry_rules: tuple[Rule, ...] = Field(min_length=1)
    exit_rules: tuple[Rule, ...] = ()
    take_profit_pct: float = Field(gt=0)
    stop_loss_pct: float = Field(gt=0, le=100)
    max_hold_minutes: int = Field(gt=0)
    initial_cash_usd: float = Field(default=10_000, gt=0)
    position_size_usd: float = Field(gt=0)
    max_positions: int = Field(default=5, gt=0)
    risk: Risk = Field(default_factory=Risk)
    costs: Costs = Field(default_factory=Costs)

    @model_validator(mode="after")
    def valid_position_size(self):
        if self.position_size_usd + self.costs.priority_fee_usd > self.initial_cash_usd:
            raise ValueError("initial_cash_usd must cover a position and its priority fee")
        return self

    @property
    def version(self) -> str:
        raw = f"{ENGINE_REVISION}\n{self.model_dump_json()}"
        return sha256(raw.encode()).hexdigest()[:16]


def load_strategies(directory: Path = STRATEGY_DIRECTORY) -> dict[str, StrategyConfig]:
    strategies = {}
    for path in sorted(directory.glob("*.yaml")):
        strategy = StrategyConfig.model_validate(yaml.safe_load(path.read_text()))
        if strategy.id in strategies:
            raise ValueError(f"Duplicate strategy id in {path.name}")
        strategies[strategy.id] = strategy
    return strategies


def age_minutes(snapshot: Snapshot) -> float:
    return (snapshot.observed_at - snapshot.first_pool_at).total_seconds() / 60


def features_at(snapshot: Snapshot, previous: Snapshot | None) -> dict[str, float | None]:
    liquidity = snapshot.liquidity_usd
    growth = None
    if liquidity is not None and previous and previous.liquidity_usd and previous.liquidity_usd > 0:
        gap = (snapshot.observed_at - previous.observed_at).total_seconds()
        if 0 < gap <= 1800:
            growth = (liquidity / previous.liquidity_usd - 1) * 100
    turnover = None
    if liquidity and liquidity > 0 and snapshot.volume_1h_usd is not None:
        turnover = snapshot.volume_1h_usd / liquidity
    return {
        "age_minutes": age_minutes(snapshot),
        "price_change_5m_pct": snapshot.price_change_5m_pct,
        "liquidity_usd": liquidity,
        "liquidity_growth_pct": growth,
        "volume_1h_usd": snapshot.volume_1h_usd,
        "volume_to_liquidity": turnover,
        "holder_count": snapshot.holder_count,
        "top_holder_pct": snapshot.top_holder_pct,
    }
