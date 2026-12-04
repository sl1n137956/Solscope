"""A point-in-time, long-only snapshot simulator shared by research and paper trading."""

from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta
from hashlib import sha256
from math import isfinite
from typing import Any, Literal

from .analytics import display_points, summarize
from .strategies import Costs, StrategyConfig, features_at
from .tokens import Snapshot


Side = Literal["buy", "sell"]
Event = dict[str, Any]


@dataclass
class Order:
    id: str
    side: Side
    mint: str
    pool: str
    symbol: str
    reason: str
    signal_at: datetime
    ready_at: datetime
    expires_at: datetime | None
    signal_snapshot_id: int | None
    attempts: int = 0


@dataclass
class Position:
    order_id: str
    mint: str
    pool: str
    symbol: str
    entry_at: datetime
    entry_price_usd: float
    quantity: float
    spent_usd: float
    failed_exit_fees_usd: float = 0


@dataclass
class CostTotals:
    dex_fees_usd: float = 0
    priority_fees_usd: float = 0
    slippage_usd: float = 0
    failed_transactions: int = 0


@dataclass(frozen=True)
class Fill:
    quantity: float
    settlement_usd: float
    mid_price_usd: float
    execution_price_usd: float
    dex_fee_usd: float
    priority_fee_usd: float
    slippage_usd: float


def quote_fill(
    side: Side, price_usd: float, liquidity_usd: float, amount: float, costs: Costs,
    *, pool_fee_pct: float | None = None, slippage_multiplier: float = 1,
) -> Fill:
    """Approximate a balanced constant-product pool plus a fixed spread floor.

    Buys take a USD input and settle in tokens. Sells take a token input and
    settle in USD. Both payloads report positive settlement/cost amounts.
    """
    reserve_usd = liquidity_usd / (2 * slippage_multiplier)
    gross_usd = amount if side == "buy" else amount * price_usd
    dex_rate = (
        pool_fee_pct / 100
        if isinstance(pool_fee_pct, (int, float)) and not isinstance(pool_fee_pct, bool)
        and 0 <= pool_fee_pct < 100
        else costs.dex_fee_bps / 10_000
    )
    dex_fee = gross_usd * dex_rate
    net_input = gross_usd - dex_fee
    spread_multiplier = (1 - costs.base_slippage_bps / 10_000) ** slippage_multiplier
    output_usd = net_input / (1 + net_input / reserve_usd) * spread_multiplier
    slippage = net_input - output_usd
    if side == "buy":
        quantity = output_usd / price_usd
        settlement = amount + costs.priority_fee_usd
        execution_price = net_input / quantity
    else:
        quantity = amount
        settlement = output_usd
        execution_price = output_usd / (net_input / price_usd)
    return Fill(quantity, settlement, price_usd, execution_price, dex_fee, costs.priority_fee_usd, slippage)


def _dump_dataclass(value) -> dict:
    return {
        key: item.isoformat() if isinstance(item, datetime) else item
        for key, item in asdict(value).items()
    }


def _read_dataclass(cls, values: dict, time_keys: tuple[str, ...]):
    values = dict(values)
    for key in time_keys:
        if values[key] is not None:
            values[key] = datetime.fromisoformat(values[key])
    return cls(**values)


_SNAPSHOT_KEYS = {item.name for item in fields(Snapshot)}


class Engine:
    def __init__(
        self, config: StrategyConfig, state: dict | None = None, *,
        extra_fill_delay_seconds: int = 0, slippage_multiplier: float = 1,
    ):
        self.config = config
        self.fill_delay_seconds = config.costs.fill_delay_seconds + extra_fill_delay_seconds
        self.slippage_multiplier = slippage_multiplier
        self.strategy_version = config.version
        if state and state["strategy_version"] != self.strategy_version:
            raise ValueError("Paper state was created by another strategy version")
        state = state or {}
        self.cash_usd = state.get("cash_usd", config.initial_cash_usd)
        self.costs = CostTotals(**state.get("costs", {}))
        self.now = datetime.fromisoformat(state["now"]) if state.get("now") else None
        last_prune = state.get("last_prune_at")
        self._last_prune = datetime.fromisoformat(last_prune) if last_prune else self.now
        self.orders = {
            values["mint"]: _read_dataclass(Order, values, ("signal_at", "ready_at", "expires_at"))
            for values in state.get("orders", {}).values()
        }
        self.positions = {
            values["mint"]: _read_dataclass(Position, values, ("entry_at",))
            for values in state.get("positions", {}).values()
        }
        self.latest = {}
        for values in state.get("latest", []):
            values = {key: value for key, value in values.items() if key in _SNAPSHOT_KEYS}
            snapshot = _read_dataclass(Snapshot, values, ("observed_at", "recorded_at", "first_pool_at"))
            self.latest[(snapshot.mint, snapshot.pool)] = snapshot

    @property
    def open_positions(self) -> int:
        return len(self.positions)

    @property
    def pending_orders(self) -> int:
        return len(self.orders)

    @property
    def equity_usd(self) -> float:
        return self.cash_usd + sum(self._liquidation_value(position) for position in self.positions.values())

    def open_trade_marks(self) -> dict[str, float]:
        return {
            position.order_id: (
                self._liquidation_value(position) - position.spent_usd - position.failed_exit_fees_usd
            )
            for position in self.positions.values()
        }

    def state_dict(self) -> dict:
        return {
            "strategy_version": self.strategy_version,
            "cash_usd": self.cash_usd,
            "costs": asdict(self.costs),
            "now": self.now.isoformat() if self.now else None,
            "last_prune_at": self._last_prune.isoformat() if self._last_prune else None,
            "orders": {mint: _dump_dataclass(order) for mint, order in self.orders.items()},
            "positions": {mint: _dump_dataclass(position) for mint, position in self.positions.items()},
            "latest": [snapshot.as_dict() for snapshot in self.latest.values()],
        }

    def step(
        self, snapshot: Snapshot, *, warmup: bool = False, entry_score: float | None = None,
        minimum_score: float | None = None,
    ) -> list[Event]:
        now = snapshot.available_at
        if self.now and now < self.now:
            raise ValueError("Snapshots must be in nondecreasing availability order")
        self.now = now
        self._prune_quotes()
        key = (snapshot.mint, snapshot.pool)
        previous = self.latest.get(key)
        if previous and snapshot.observed_at <= previous.observed_at:
            return []
        self.latest[key] = snapshot
        if warmup:
            return []

        events = self._expire_orders(snapshot)
        order = self.orders.get(snapshot.mint)
        if order:
            if order.pool == snapshot.pool and snapshot.observed_at >= order.ready_at:
                events.extend(self._attempt(order, snapshot))
            return events

        position = self.positions.get(snapshot.mint)
        if position and position.pool != snapshot.pool:
            return events
        features = features_at(snapshot, previous)
        if position:
            reason = self._exit_reason(position, snapshot, features)
            if reason:
                events.append(self._schedule(snapshot, "sell", reason))
            return events

        if not all(rule.matches(features) for rule in self.config.entry_rules):
            return events
        reason = self.config.risk.rejection(snapshot)
        if entry_score is not None and not isfinite(entry_score):
            entry_score = None
        if not reason and minimum_score is not None and (entry_score is None or entry_score < minimum_score):
            reason = "score_below_minimum_or_unknown"
        if not reason and self.open_positions + sum(o.side == "buy" for o in self.orders.values()) >= self.config.max_positions:
            reason = "position_limit_reached"
        cost_budget = self.config.position_size_usd + self.config.costs.priority_fee_usd
        reserved_cash = cost_budget * sum(o.side == "buy" for o in self.orders.values())
        if not reason and self.cash_usd - reserved_cash < cost_budget:
            reason = "insufficient_paper_cash"
        if reason:
            events.append(self._event("blocked", snapshot, side="buy", reason=reason, score=entry_score))
        else:
            event = self._schedule(snapshot, "buy", "entry_rules")
            event["score"] = entry_score
            events.append(event)
        return events

    def _prune_quotes(self):
        if self._last_prune and self.now - self._last_prune < timedelta(minutes=1):
            return
        cutoff = self.now - timedelta(minutes=max(30, self.config.costs.stale_mark_minutes))
        self.latest = {
            key: snapshot for key, snapshot in self.latest.items() if snapshot.observed_at >= cutoff
        }
        self._last_prune = self.now

    def _expire_orders(self, snapshot: Snapshot) -> list[Event]:
        expired = [
            order for order in self.orders.values()
            if order.expires_at and self.now >= order.expires_at
        ]
        for order in expired:
            del self.orders[order.mint]
        return [self._event("cancelled", snapshot, order, reason="entry_order_expired") for order in expired]

    def _liquidation_value(self, position: Position) -> float:
        current = self.latest.get((position.mint, position.pool))
        timeout = timedelta(minutes=self.config.costs.stale_mark_minutes)
        if not current or self.now - current.observed_at > timeout or not self._executable(current):
            return 0.0
        fill = self._quote("sell", current, position.quantity)
        return max(0, fill.settlement_usd - fill.priority_fee_usd)

    def _exit_reason(self, position: Position, snapshot: Snapshot, features: dict) -> str | None:
        if snapshot.status == "rugged":
            return "pool_rugged"
        liquidation = self._liquidation_value(position)
        pnl_pct = (liquidation / position.spent_usd - 1) * 100
        if self._executable(snapshot):
            if pnl_pct >= self.config.take_profit_pct:
                return "take_profit"
            if pnl_pct <= -self.config.stop_loss_pct:
                return "stop_loss"
        if self.now - position.entry_at >= timedelta(minutes=self.config.max_hold_minutes):
            return "max_hold"
        if any(rule.matches(features) for rule in self.config.exit_rules):
            return "exit_rule"
        return None

    @staticmethod
    def _executable(snapshot: Snapshot) -> bool:
        return bool(
            snapshot.price_usd and isfinite(snapshot.price_usd) and snapshot.price_usd > 0
            and snapshot.liquidity_usd and isfinite(snapshot.liquidity_usd) and snapshot.liquidity_usd > 0
            and snapshot.honeypot != "fail"
        )

    def _schedule(self, snapshot: Snapshot, side: Side, reason: str) -> Event:
        costs = self.config.costs
        raw_id = f"{self.strategy_version}|{snapshot.mint}|{snapshot.pool}|{side}|{self.now.isoformat()}"
        order = Order(
            id=sha256(raw_id.encode()).hexdigest()[:24],
            side=side,
            mint=snapshot.mint,
            pool=snapshot.pool,
            symbol=snapshot.symbol,
            reason=reason,
            signal_at=self.now,
            ready_at=self.now + timedelta(seconds=self.fill_delay_seconds),
            expires_at=self.now + timedelta(minutes=costs.entry_timeout_minutes) if side == "buy" else None,
            signal_snapshot_id=snapshot.id,
        )
        self.orders[snapshot.mint] = order
        return self._event("signal", snapshot, order, signal_price_usd=snapshot.price_usd,
                           fill_eligible_at=order.ready_at.isoformat())

    def _attempt(self, order: Order, snapshot: Snapshot) -> list[Event]:
        costs = self.config.costs
        if order.side == "sell" and snapshot.status == "rugged" and snapshot.liquidity_usd == 0:
            del self.orders[order.mint]
            return [self._close_position(order, snapshot, 0.0, reason="confirmed_pool_loss")]
        if order.side == "buy":
            rejection = self.config.risk.rejection(snapshot)
            if not rejection and self.cash_usd < self.config.position_size_usd + costs.priority_fee_usd:
                rejection = "insufficient_paper_cash"
            if rejection:
                del self.orders[order.mint]
                return [self._event("cancelled", snapshot, order, reason=rejection)]
        if not self._executable(snapshot):
            return [self._event("blocked", snapshot, order, reason="exit_route_unavailable")]
        if self.cash_usd < costs.priority_fee_usd:
            return [self._event("blocked", snapshot, order, reason="insufficient_priority_fee_cash")]

        order.attempts += 1
        if self._transaction_fails(order, snapshot):
            return [self._failed_fill(order, snapshot)]
        amount = self.config.position_size_usd if order.side == "buy" else self.positions[order.mint].quantity
        fill = self._quote(order.side, snapshot, amount)
        self.costs.dex_fees_usd += fill.dex_fee_usd
        self.costs.slippage_usd += fill.slippage_usd
        self.costs.priority_fees_usd += fill.priority_fee_usd
        details = asdict(fill)
        details["liquidity_usd"] = snapshot.liquidity_usd
        filled = self._event("filled", snapshot, order, **details)
        del self.orders[order.mint]

        if order.side == "buy":
            self.cash_usd -= fill.settlement_usd
            self.positions[order.mint] = Position(
                order.id, order.mint, order.pool, order.symbol, self.now,
                fill.settlement_usd / fill.quantity, fill.quantity, fill.settlement_usd,
            )
            return [filled]

        proceeds = fill.settlement_usd - fill.priority_fee_usd
        return [filled, self._close_position(order, snapshot, proceeds, reason=order.reason)]

    def _quote(self, side: Side, snapshot: Snapshot, amount: float) -> Fill:
        return quote_fill(
            side, snapshot.price_usd, snapshot.liquidity_usd, amount, self.config.costs,
            pool_fee_pct=snapshot.provenance.get("pool_fee_pct"),
            slippage_multiplier=self.slippage_multiplier,
        )

    def _close_position(self, order: Order, snapshot: Snapshot, proceeds: float, *, reason: str) -> Event:
        position = self.positions.pop(order.mint)
        self.cash_usd += proceeds
        spent = position.spent_usd + position.failed_exit_fees_usd
        pnl = proceeds - spent
        return self._event(
            "outcome", snapshot, order,
            reason=reason,
            entry_order_id=position.order_id,
            entry_at=position.entry_at.isoformat(),
            exit_at=self.now.isoformat(),
            entry_price_usd=position.entry_price_usd,
            exit_price_usd=proceeds / position.quantity,
            entry_cost_usd=spent,
            exit_proceeds_usd=proceeds,
            quantity=position.quantity,
            pnl_usd=pnl,
            return_pct=pnl / spent * 100,
            holding_minutes=(self.now - position.entry_at).total_seconds() / 60,
        )

    def _transaction_fails(self, order: Order, snapshot: Snapshot) -> bool:
        costs = self.config.costs
        key = f"{costs.failure_seed}|{order.mint}|{order.pool}|{order.side}|{snapshot.observed_at.isoformat()}|{order.attempts}"
        draw = int.from_bytes(sha256(key.encode()).digest()[:8], "big") / (1 << 64)
        return draw < costs.failed_transaction_rate

    def _failed_fill(self, order: Order, snapshot: Snapshot) -> Event:
        fee = self.config.costs.priority_fee_usd
        self.cash_usd -= fee
        self.costs.priority_fees_usd += fee
        self.costs.failed_transactions += 1
        if order.side == "sell":
            self.positions[order.mint].failed_exit_fees_usd += fee
        else:
            del self.orders[order.mint]
        return self._event("failed", snapshot, order, reason="simulated_transaction_failure",
                           priority_fee_usd=fee, will_retry=order.side == "sell")

    @staticmethod
    def _event(kind: str, snapshot: Snapshot, order: Order | None = None, **details) -> Event:
        event = {
            "type": kind,
            "timestamp": snapshot.available_at.isoformat(),
            "snapshot_id": snapshot.id,
            "mint": order.mint if order else snapshot.mint,
            "pool": order.pool if order else snapshot.pool,
            "symbol": order.symbol if order else snapshot.symbol,
        }
        if order:
            event.update(
                side=order.side, order_id=order.id, reason=order.reason,
                signal_at=order.signal_at.isoformat(), signal_snapshot_id=order.signal_snapshot_id,
                attempt=order.attempts,
            )
        event.update(details)
        return event


def run_backtest(
    config: StrategyConfig,
    snapshots: Iterable[Snapshot],
    *,
    warmup: Iterable[Snapshot] = (),
    score: Callable[[Snapshot], float | None] | None = None,
    minimum_score: float | None = None,
    extra_fill_delay_seconds: int = 0,
    slippage_multiplier: float = 1,
) -> dict:
    engine = Engine(
        config,
        extra_fill_delay_seconds=extra_fill_delay_seconds,
        slippage_multiplier=slippage_multiplier,
    )
    for snapshot in warmup:
        engine.step(snapshot, warmup=True)

    equity_points: list[dict] = []
    unrealized_marks: list[dict] = []
    trades: list[Event] = []
    exit_indexes = {}
    counts: dict[str, int] = {}
    for snapshot in snapshots:
        timestamp = snapshot.available_at.isoformat()
        if not equity_points:
            equity_points.append({"timestamp": timestamp, "equity_usd": config.initial_cash_usd})
            unrealized_marks.append({})
        entry_score = score(snapshot) if score else None
        for event in engine.step(snapshot, entry_score=entry_score, minimum_score=minimum_score):
            kind = event["type"]
            counts[kind] = counts.get(kind, 0) + 1
            if kind == "outcome":
                trades.append(event)
                exit_indexes[event["entry_order_id"]] = len(equity_points)
        equity_points.append({"timestamp": timestamp, "equity_usd": engine.equity_usd})
        unrealized_marks.append(engine.open_trade_marks())

    winners = sorted(
        (trade for trade in trades if trade["pnl_usd"] > 0),
        key=lambda trade: trade["pnl_usd"],
        reverse=True,
    )[:3]
    excluded_ids = {trade["entry_order_id"] for trade in winners}
    remaining = [trade for trade in trades if trade["entry_order_id"] not in excluded_ids]
    adjusted_equity = []
    for index, (point, marks) in enumerate(zip(equity_points, unrealized_marks)):
        adjustment = sum(
            trade["pnl_usd"] if index >= exit_indexes[trade["entry_order_id"]]
            else marks.get(trade["entry_order_id"], 0)
            for trade in winners
        )
        adjusted_equity.append({**point, "equity_usd": point["equity_usd"] - adjustment})

    return {
        "strategy_id": config.id,
        "strategy_version": config.version,
        "initial_cash_usd": config.initial_cash_usd,
        "metrics": summarize(config.initial_cash_usd, equity_points, trades),
        "without_top_3": summarize(config.initial_cash_usd, adjusted_equity, remaining),
        "equity_curve": display_points(equity_points),
        "equity_curve_without_top_3": display_points(adjusted_equity),
        "trades": trades,
        "excluded_top_trades": winners,
        "open_positions": engine.open_positions,
        "pending_orders": engine.pending_orders,
        "failed_transactions": engine.costs.failed_transactions,
        "costs": asdict(engine.costs),
        "event_counts": counts,
    }
