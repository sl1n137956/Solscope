from json import dumps

from pytest import approx

from app.analytics import display_points, summarize


def _equity(values):
    return [
        {"timestamp": str(index), "equity_usd": value}
        for index, value in enumerate(values)
    ]


def test_performance_accounts_for_drawdowns_before_recovery_and_roundtrips_to_json():
    trades = [{"pnl_usd": 40}, {"pnl_usd": -35}, {"pnl_usd": 15}]
    report = summarize(100, _equity([100, 140, 130, 105, 120]), trades)

    assert report["total_return_pct"] == approx(20)
    assert report["win_rate_pct"] == approx(200 / 3)
    assert report["max_drawdown_pct"] == approx(25)
    assert report["profit_factor"] == approx(55 / 35)
    assert report["average_trade_usd"] == approx(20 / 3)
    assert report["trade_count"] == 3
    assert report["confidence_warning"] is True
    dumps(report, allow_nan=False)


def test_no_trades_and_the_hundred_trade_confidence_boundary():
    blank = summarize(100, [], [])
    assert blank == {
        "total_return_pct": 0,
        "win_rate_pct": 0,
        "max_drawdown_pct": 0,
        "profit_factor": None,
        "average_trade_usd": 0,
        "trade_count": 0,
        "confidence_warning": True,
    }
    hundred_break_even_trades = [{"pnl_usd": 0}] * 100
    at_boundary = summarize(100, _equity([100]), hundred_break_even_trades)
    assert at_boundary["confidence_warning"] is False
    assert at_boundary["win_rate_pct"] == 0
    assert at_boundary["profit_factor"] is None


def test_equity_can_recover_from_an_illiquid_mark_to_zero():
    report = summarize(100, _equity([100, 0, 20]), [])

    assert report["total_return_pct"] == approx(-80)
    assert report["max_drawdown_pct"] == approx(100)
    dumps(report, allow_nan=False)


def test_display_curve_preserves_start_end_peaks_and_troughs_within_limit():
    values = [100] * 1_000
    values[123] = 200
    values[234] = 10
    points = _equity(values)
    chart = display_points(points, max_points=100)

    assert len(chart) <= 100
    assert chart[0] == points[0]
    assert chart[-1] == points[-1]
    assert points[123] in chart
    assert points[234] in chart
    assert chart == sorted(chart, key=lambda point: int(point["timestamp"]))
    assert display_points(points, max_points=2) == [points[0], points[-1]]
