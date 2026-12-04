from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from . import auth, backtests

from .db import Database
from .settings import settings
from .strategies import Risk


db = Database(settings.database_url)
feed_risk = Risk()


@asynccontextmanager
async def lifespan(app: FastAPI):
    auth.assert_startup(settings)
    db.initialize()
    auth.initialize(db)
    backtests.initialize(db)
    _paper().initialize()
    _models().initialize()
    yield


app = FastAPI(title='Solscope Paper Research', version='1.0', lifespan=lifespan)


@app.middleware('http')
async def require_session(request: Request, call_next):
    return await auth.enforce(request, call_next, db, settings)


@app.get('/api/health')
def health():
    with db.connect() as connection:
        connection.execute('SELECT 1')
    return {'status': 'ok', 'mode': settings.data_mode}


@app.get('/api/session')
def session(request: Request, response: Response):
    return auth.session_payload(db, request, response, settings)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


@app.post('/api/login')
def login(body: LoginRequest, request: Request, response: Response):
    return auth.login(db, request, response, settings, body.username, body.password)


@app.post('/api/logout')
def logout(request: Request, response: Response):
    auth.logout(db, request, response, settings)
    return {'authenticated': False}


@app.get('/api/tokens')
def tokens():
    snapshots = db.latest_tokens(source=settings.data_mode)
    updated_at = max((snap.available_at for snap in snapshots), default=None)
    now = updated_at if settings.data_mode == 'demo' and updated_at else datetime.now(timezone.utc)

    def is_stale(snap):
        return settings.data_mode == 'live' and now - snap.available_at > timedelta(
            seconds=max(300, 5 * settings.poll_seconds),
        )

    def passes_safety(snap):
        return not is_stale(snap) and feed_risk.rejection(snap) is None

    qualified = sum(passes_safety(snap) for snap in snapshots)
    scores = _models().champion_scores(snapshots) if snapshots else {}
    liquidity = [snap.liquidity_usd for snap in snapshots if snap.liquidity_usd is not None and snap.status == 'active']
    return {
        'mode': settings.data_mode,
        'updated_at': updated_at,
        'summary': {
            'tracked': len(snapshots),
            'qualified': qualified,
            'median_liquidity': median(liquidity) if liquidity else None,
            'launches_24h': sum(
                snap.first_pool_at is not None and now - timedelta(hours=24) <= snap.first_pool_at <= now
                for snap in snapshots
            ),
        },
        'tokens': [
            {**snap.as_dict(), 'passes_safety': passes_safety(snap), 'is_stale': is_stale(snap),
             'model_score': scores.get(snap.mint)}
            for snap in snapshots
        ],
    }


class BacktestRequest(BaseModel):
    strategy_id: str
    segment: Literal['train', 'validation', 'test'] = 'validation'
    confirm_test: bool = False


@app.get('/api/strategies')
def strategies():
    from .strategies import load_strategies

    return {
        'strategies': [
            {**strategy.model_dump(mode='json'), 'version': strategy.version}
            for strategy in load_strategies().values()
        ],
    }


@app.get('/api/backtests')
def backtest_list():
    return {
        'mode': settings.data_mode,
        'split': backtests.get_split(db, settings.data_mode),
        'results': backtests.list_results(db, settings.data_mode),
    }


@app.get('/api/backtests/{result_id}')
def backtest_detail(result_id: int):
    result = backtests.get_result(db, settings.data_mode, result_id)
    if result is None:
        raise HTTPException(404, 'Backtest result not found.')
    return result


@app.post('/api/backtests/{result_id}/stress')
def backtest_stress(result_id: int):
    try:
        result = backtests.stress_result(db, settings.data_mode, result_id)
    except (backtests.StressUnavailable, backtests.InsufficientHistory) as error:
        raise HTTPException(422, str(error)) from error
    if result is None:
        raise HTTPException(404, 'Backtest result not found.')
    return result


@app.post('/api/backtests')
def backtest_start(request: BacktestRequest):
    from .strategies import load_strategies

    strategy = load_strategies().get(request.strategy_id)
    if strategy is None:
        raise HTTPException(404, 'Strategy not found.')
    if request.segment == 'test' and not request.confirm_test:
        raise HTTPException(400, 'Confirm use of the untouched test for this strategy version.')
    try:
        return backtests.run_segment(db, settings.data_mode, strategy, request.segment)
    except backtests.TestAlreadyUsed as error:
        raise HTTPException(409, str(error)) from error
    except backtests.InsufficientHistory as error:
        raise HTTPException(422, str(error)) from error


def _paper():
    from .forward import ForwardTester

    return ForwardTester(db, settings.data_mode)


@app.get('/api/forward')
def forward_results():
    validation = {
        (row['strategy_id'], row['strategy_version']): row['metrics']
        for row in backtests.list_results(db, settings.data_mode)
        if row['segment'] == 'validation'
    }
    return _paper().reports(validation_by_strategy=validation)


@app.post('/api/forward/replay')
def replay_demo():
    if settings.data_mode != 'demo':
        raise HTTPException(409, 'Replay is only available for the synthetic demo dataset.')
    return {'processed': _paper().replay_demo(scorers=_models().scorers())}


@app.get('/api/forward/calendar')
def forward_calendar(
    run_id: Annotated[str, Query(min_length=1, max_length=150)],
    month: Annotated[str, Query(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')],
):
    try:
        result = _paper().calendar(run_id, date.fromisoformat(f'{month}-01'))
    except (ValueError, OverflowError) as error:
        raise HTTPException(422, 'Choose a valid calendar month.') from error
    if result is None:
        raise HTTPException(404, 'Paper portfolio was not found.')
    return result


@app.get('/api/trades')
def trade_log(
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    event_type: Literal['signal', 'blocked', 'filled', 'failed', 'cancelled', 'outcome'] | None = None,
    strategy_id: str | None = None,
    run_id: str | None = None,
    day: date | None = None,
):
    if day == date.max:
        raise HTTPException(422, 'Choose a valid event day.')
    return _paper().trade_log(limit=limit, offset=offset, event_type=event_type, strategy_id=strategy_id,
                              run_id=run_id, day=day)


def _models():
    from .model import ModelRegistry

    return ModelRegistry(db, settings.data_mode, _paper(), challenger_days=settings.challenger_days,
                         min_forward_trades=settings.model_min_forward_trades)


@app.get('/api/models')
def model_status():
    return _models().status()


@app.get('/api/models/{version_id}/dataset')
def model_dataset(version_id: str):
    from .model import ModelError

    try:
        return _models().dataset(version_id)
    except ModelError as error:
        raise HTTPException(404, str(error)) from error


class ModelAction(BaseModel):
    version_id: str | None = None


@app.post('/api/models/{action}')
def model_action(action: Literal['train', 'approve', 'rollback'], request: ModelAction):
    from .model import ModelError

    registry = _models()
    try:
        if action == 'train':
            return registry.train()
        if action == 'approve':
            if request.version_id is None:
                raise HTTPException(400, 'Choose a model version to approve.')
            return registry.approve(request.version_id)
        return registry.rollback(request.version_id)
    except ModelError as error:
        raise HTTPException(409, str(error)) from error


@app.get('/api/market-activity')
def market_activity():
    from .activity import tape

    return tape.read()


@app.get('/api/data-coverage')
def data_coverage():
    with db.connect() as connection:
        bounds = connection.execute(
            'SELECT min(available_at) AS first_snapshot_at, max(available_at) AS last_snapshot_at FROM token_snapshots WHERE source = %s',
            (settings.data_mode,),
        ).fetchone()
    rows = db.latest_tokens(source=settings.data_mode)
    now = datetime.now(timezone.utc)
    return {
        **bounds, 'mode': settings.data_mode, 'tokens': len(rows),
        'stale_tokens': sum(settings.data_mode == 'live' and now - row.available_at >
                            timedelta(seconds=max(300, 5 * settings.poll_seconds)) for row in rows),
        'missing_holder': sum(row.holder_count is None or row.top_holder_pct is None for row in rows),
        'missing_authority': sum(row.mint_authority_revoked is None or row.freeze_authority_revoked is None for row in rows),
        'missing_sellability': sum(row.honeypot == 'unknown' for row in rows),
    }
