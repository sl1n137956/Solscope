from collections.abc import Sequence
from typing import TypedDict

import pandas as pd
from vectorbt.generic.drawdowns import Drawdowns
from vectorbt.returns.accessors import ReturnsAccessor


class EquityPoint(TypedDict):
    timestamp: str
    equity_usd: float


class TradeProfit(TypedDict):
    pnl_usd: float


def summarize(
    initial_cash_usd: float,
    equity_points: Sequence[EquityPoint],
    trades: Sequence[TradeProfit],
) -> dict[str, float | int | bool | None]:
    if initial_cash_usd <= 0:
        raise ValueError("Initial cash must be positive.")

    equity = pd.Series([point["equity_usd"] for point in equity_points], dtype="float64")
    if equity.empty:
        total_return = 0.0
        max_drawdown = 0.0
    elif equity.le(0).any():
        # A return cannot be compounded through a zero balance. Use the equity levels directly.
        equity = pd.concat([pd.Series([initial_cash_usd]), equity], ignore_index=True)
        total_return = float(equity.iloc[-1] / initial_cash_usd - 1) * 100
        max_drawdown = -float(Drawdowns.from_ts(equity).max_drawdown()) * 100
    else:
        returns = ReturnsAccessor.from_value(equity, init_value=initial_cash_usd)
        total_return = float(returns.total()) * 100
        max_drawdown = abs(float(returns.max_drawdown())) * 100

    profits = pd.Series([trade["pnl_usd"] for trade in trades], dtype="float64")
    winners = profits[profits > 0]
    gross_loss = float(-profits[profits < 0].sum())
    count = len(trades)
    return {
        "total_return_pct": total_return,
        "win_rate_pct": 100 * len(winners) / count if count else 0.0,
        "max_drawdown_pct": max_drawdown,
        "profit_factor": float(winners.sum()) / gross_loss if gross_loss else None,
        "average_trade_usd": float(profits.mean()) if count else 0.0,
        "trade_count": count,
        "confidence_warning": count < 100,
    }


def display_points(equity_points: Sequence[EquityPoint], max_points: int = 450) -> list[EquityPoint]:
    """Return a bounded curve that retains endpoints and local extremes."""
    if max_points < 2:
        raise ValueError("An equity curve needs room for both endpoints.")
    if len(equity_points) <= max_points:
        return list(equity_points)

    interior = len(equity_points) - 2
    buckets = (max_points - 2) // 2
    if buckets == 0:
        return [equity_points[0], equity_points[-1]]
    selected = [equity_points[0]]
    for index in range(buckets):
        start = 1 + index * interior // buckets
        stop = 1 + (index + 1) * interior // buckets
        indices = range(start, stop)
        low = min(indices, key=lambda offset: equity_points[offset]["equity_usd"])
        high = max(indices, key=lambda offset: equity_points[offset]["equity_usd"])
        selected.extend(equity_points[offset] for offset in sorted({low, high}))
    selected.append(equity_points[-1])
    return selected
