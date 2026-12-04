import argparse
import getpass
import logging
from time import monotonic, sleep

from .auth import assert_startup, hash_password, initialize as initialize_auth
from .db import Database
from .settings import settings


log = logging.getLogger(__name__)


def main():
    parser = argparse.ArgumentParser(description='Solscope data and paper research jobs')
    parser.add_argument(
        'command',
        choices=('init', 'seed', 'collect', 'collect-once', 'paper', 'replay', 'model-worker', 'serve', 'hash-password'),
    )
    command = parser.parse_args().command
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if command == 'hash-password':
        password = getpass.getpass('Password: ')
        confirm = getpass.getpass('Confirm password: ')
        if password != confirm:
            parser.error('Passwords did not match.')
        try:
            print(hash_password(password))
        except ValueError as error:
            parser.error(str(error))
        return
    if command == 'serve':
        assert_startup(settings)
        import uvicorn
        uvicorn.run('app.main:app', host=settings.bind_host, port=settings.api_port)
        return
    db = Database(settings.database_url)
    db.initialize()
    initialize_auth(db)
    if command == 'seed':
        from .fixtures import demo_snapshots

        if db.latest_tokens(source='demo', limit=1):
            log.info('The demo dataset is already present')
            return
        log.info('Stored %s demo snapshots', db.store_snapshots(demo_snapshots()))
    if command in ('init', 'paper', 'replay', 'collect', 'collect-once', 'model-worker'):
        from . import backtests
        from .forward import ForwardTester

        backtests.initialize(db)
        paper = ForwardTester(db, settings.data_mode)
        paper.initialize()
    if command in ('paper', 'replay', 'model-worker'):
        from .model import ModelRegistry

        registry = ModelRegistry(db, settings.data_mode, paper, challenger_days=settings.challenger_days,
                                 min_forward_trades=settings.model_min_forward_trades)
        registry.initialize()
    if command == 'model-worker':
        if settings.data_mode != 'live':
            parser.error('Set DATA_MODE=live for scheduled retraining')
        while True:
            try:
                registry.train_if_due(settings.retrain_interval_hours)
                registry.detect_drift()
            except Exception as error:
                log.warning('Model monitoring cycle: %s', error)
            sleep(60)
    if command == 'replay':
        if settings.data_mode != 'demo':
            parser.error('Set DATA_MODE=demo to replay the synthetic demo cohort')
        log.info('Processed %s forward observations', paper.replay_demo(scorers=registry.scorers()))
    if command == 'paper':
        if settings.data_mode != 'live':
            parser.error('Set DATA_MODE=live for the paper worker, or run replay in demo mode')
        paper.run_live(scorer_provider=registry.scorers)
    if command in ('collect', 'collect-once'):
        from .collector import Collector

        if settings.data_mode != 'live':
            parser.error('Set DATA_MODE=live to run the public collector')
        collector = Collector(
            db, api_key=settings.jupiter_api_key or None, rpc_url=settings.solana_rpc_url,
            priority_mints=paper.active_mints,
        )
        while True:
            started = monotonic()
            log.info('Collecting public Solana snapshots')
            error = None
            try:
                log.info('Stored %s live snapshots', collector.collect_once())
            except Exception as exc:
                error = exc
                log.error('Collection cycle failed with %s', type(exc).__name__)
            if error is not None and command == 'collect-once':
                raise SystemExit(1)
            if command == 'collect-once':
                break
            sleep(max(1, settings.poll_seconds - (monotonic() - started)))


if __name__ == '__main__':
    main()
