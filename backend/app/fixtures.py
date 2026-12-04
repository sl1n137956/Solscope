"""Reproducible, synthetic market observations for the demo workspace."""

from datetime import UTC, datetime, timedelta
from random import Random
from typing import Iterator

from .tokens import Snapshot


DEMO_AS_OF = datetime(2026, 12, 3, tzinfo=UTC)
_SEED = 270713
_OBSERVATION_MINUTES = (
    0, 5, 10, 15, 20, 25, 30, 40, 50, 60, 75, 90, 105, 120, 150, 180,
    210, 240, 300, 360, 480, 720, 1080, 1440,
)
_TOKENS = (
    ("MOCHI", "Mochi Cat"),
    ("GECKO", "Moon Gecko"),
    ("TOAD", "Turbo Toad"),
    ("NEON", "Neon Rat"),
    ("PUG", "Space Pug"),
    ("BENTO", "Bento Box"),
    ("RFROG", "Retro Frog"),
    ("CAPY", "Pixel Capybara"),
    ("LLAMA", "Laser Llama"),
    ("FINCH", "Cosmic Finch"),
    ("MISO", "Miso Moon"),
    ("PAWS", "Static Paws"),
    ("COMET", "Comet Club"),
    ("KIWI", "Kiwi Circuit"),
    ("TUNA", "Tuna Orbit"),
    ("CRUMB", "Cookie Crumb"),
    ("SQUID", "Squid Arcade"),
    ("DUSK", "Dusk Dog"),
    ("SPROUT", "Rocket Sprout"),
    ("MOTH", "Disco Moth"),
)
_VENUES = ("Raydium", "Meteora", "Orca", "PumpSwap")


def _price_five_minutes_ago(prices: list[tuple[float, float]], minute: float) -> float | None:
    reference_minute = minute - 5
    for (earlier_age, earlier_price), (later_age, later_price) in reversed(
        list(zip(prices, prices[1:]))
    ):
        if earlier_age <= reference_minute <= later_age:
            share = (reference_minute - earlier_age) / (later_age - earlier_age)
            return earlier_price + share * (later_price - earlier_price)
    return None


def _token_observations(
    index: int, launch: datetime, last: datetime, *, recent: bool,
) -> Iterator[Snapshot]:
    rng = Random(_SEED + index)
    symbol, name = _TOKENS[index % len(_TOKENS)]
    if not recent:
        suffix = index // len(_TOKENS)
        symbol = f"{symbol}{suffix:02}"
        name = f"{name} {suffix:02}"
    mint = f"demo-{symbol.lower()}-{index:04}"
    venue = _VENUES[index % len(_VENUES)]
    max_age = (last - launch).total_seconds() / 60
    elapsed = [minute for minute in _OBSERVATION_MINUTES if minute <= max_age]
    if elapsed[-1] != max_age:
        elapsed.append(max_age)

    base_price = 10 ** rng.uniform(-4.65, -2.35)
    base_liquidity = 10 ** rng.uniform(4.28, 5.37)
    base_holders = rng.randint(140, 970)
    concentration = rng.uniform(13, 31)
    price_trend = rng.choices((-0.07, -0.025, 0.018, 0.054, 0.095), (19, 14, 26, 28, 13))[0]
    liquidity_trend = rng.uniform(-0.035, 0.115)
    risk_roll = rng.random()
    rug_at = rng.choice((25, 40, 75, 105, 180, 240)) if risk_roll < 0.11 else None
    inactive_at = rng.choice((120, 240, 360, 480)) if 0.11 <= risk_roll < 0.22 else None
    mint_revoked = rng.random() > 0.033
    freeze_revoked = rng.random() > 0.029
    honeypot = rng.choices(("pass", "unknown", "fail"), (92, 4, 4))[0]
    if rng.random() < 0.047:
        concentration = rng.uniform(36, 59)
    if recent and index <= 2:
        # Keep the first demo launches available for inspecting healthy price histories.
        price_trend = (0.069, 0.041, -0.023)[index]
        base_liquidity = (71_000, 49_100, 117_000)[index]
        mint_revoked = freeze_revoked = True
        concentration = (19.4, 22.3, 28.1)[index]
        honeypot = "pass"
        rug_at = inactive_at = None
    if recent and index == 6:
        rug_at, inactive_at = 60, None
    if recent and index == 10:
        rug_at, inactive_at = None, 120

    price = base_price
    liquidity = base_liquidity
    volume_history: list[tuple[float, float]] = []
    prices: list[tuple[float, float]] = []
    for position, minute in enumerate(elapsed):
        status = "active"
        age_delta = minute - elapsed[position - 1] if position else 5
        if rug_at is not None and minute >= rug_at:
            status = "rugged"
            liquidity = base_liquidity * (0.002 if minute == rug_at else 0.0)
            price = base_price * (0.012 if minute == rug_at else 0.0007)
        elif inactive_at is not None and minute >= inactive_at:
            status = "inactive"
            liquidity = base_liquidity * 0.13 / (1 + (minute - inactive_at) / 90)
            price = base_price * 0.17 / (1 + (minute - inactive_at) / 360)
        elif position:
            interval = min(age_delta / 5, 2)
            momentum = price_trend if minute <= 120 else price_trend / 3
            price *= max(0.65, 1 + momentum * interval + rng.gauss(0, 0.055))
            liquidity *= max(0.72, 1 + liquidity_trend / 2 + rng.gauss(0, 0.078))
        volume = max(0, liquidity * rng.uniform(0.018, 0.16) * min(age_delta / 5, 5))
        if status != "active":
            volume *= 0.12
        volume_history.append((minute, volume))
        volume_hour = sum(value for age, value in volume_history if age > minute - 60)
        volume_day = sum(value for age, value in volume_history if age > minute - 1440)
        prices.append((minute, price))
        recent_price = _price_five_minutes_ago(prices, minute)
        change = 100 * (price / recent_price - 1) if recent_price else None
        holders = max(1, round(base_holders + (minute ** 0.72) * rng.uniform(1.9, 4.3)))
        if status != "active":
            holders = max(1, round(holders * 0.29))
        sells = rng.randint(2, 20) if status == "active" and honeypot == "pass" else 0
        observed = launch + timedelta(minutes=minute)
        yield Snapshot(
            mint=mint,
            symbol=symbol,
            name=name,
            pool=f"demo-pool-{index:04}",
            observed_at=observed,
            recorded_at=observed,
            first_pool_at=launch,
            price_usd=round(price, 12),
            liquidity_usd=round(liquidity, 2),
            volume_24h_usd=round(volume_day, 2),
            volume_1h_usd=round(volume_hour, 2),
            price_change_5m_pct=round(change, 3) if change is not None else None,
            holder_count=holders,
            top_holder_pct=round(min(100, max(0, concentration + rng.gauss(0, 1))), 2),
            mint_authority_revoked=mint_revoked,
            freeze_authority_revoked=freeze_revoked,
            honeypot=honeypot if status == "active" and minute >= 5 else "unknown",
            status=status,
            venue=venue,
            sell_count_5m=sells if minute >= 5 else 0,
            source="demo",
            provenance={"dataset": "synthetic", "version": "2026-12"},
        )


def demo_snapshots(anchor: datetime = DEMO_AS_OF) -> Iterator[Snapshot]:
    """Yield a fixed 56-day training history and a recent launch cohort in timestamp order."""
    if anchor.utcoffset() is None:
        raise ValueError("The demo anchor must include a timezone.")
    anchor = anchor.astimezone(UTC)
    rows: list[Snapshot] = []
    historical_start = anchor - timedelta(days=58)
    for launch_index in range(56 * 12):
        launch = historical_start + timedelta(hours=launch_index * 2)
        rows.extend(
            _token_observations(
                len(_TOKENS) + launch_index, launch, launch + timedelta(days=1), recent=False,
            )
        )
    for index in range(len(_TOKENS)):
        launch = anchor - timedelta(minutes=33 + index * 27)
        last = anchor - timedelta(seconds=index * 61)
        rows.extend(_token_observations(index, launch, last, recent=True))
    yield from sorted(rows, key=lambda row: (row.observed_at, row.mint))
