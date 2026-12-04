"""LightGBM token probabilities from timestamped market observations."""

from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from math import isfinite, log1p
from threading import Lock
from typing import Sequence

import lightgbm as lgb
import pandas as pd
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from .execution import quote_fill
from .strategies import StrategyConfig, age_minutes
from .tokens import Snapshot


FEATURES = (
    'age_minutes', 'price_log_usd', 'liquidity_log_usd', 'volume_1h_log_usd',
    'volume_24h_log_usd', 'price_change_5m_pct', 'holders_log', 'top_holder_pct',
    'mint_revoked', 'freeze_revoked', 'sellability_pass', 'sell_count_5m_log',
    'volume_liquidity_ratio',
)
TRAINING_PARAMETERS = {
    'objective': 'binary', 'n_estimators': 100, 'num_leaves': 15,
    'min_child_samples': 30, 'learning_rate': 0.05, 'random_state': 113,
    'n_jobs': 2, 'verbosity': -1, 'deterministic': True, 'force_col_wise': True,
}
LABEL_HORIZON = timedelta(minutes=60)
LABEL_TOLERANCE = timedelta(minutes=60)
TIME_TICK = timedelta(microseconds=1)


class TrainingError(ValueError):
    pass


@dataclass(frozen=True)
class Label:
    signal: Snapshot
    entry: Snapshot
    exit: Snapshot
    target: int


@dataclass(frozen=True)
class FitResult:
    artifact: str
    manifest: dict
    lineage: dict
    walk_forward: list[dict]
    out_of_sample: dict


def _log(value: float | None) -> float | None:
    return log1p(value) if value is not None and isfinite(value) and value >= 0 else None


def _flag(value: bool | None) -> float | None:
    return None if value is None else float(value)


def _features(row: Snapshot) -> tuple:
    liquidity = row.liquidity_usd
    volume = row.volume_1h_usd
    return (
        age_minutes(row), _log(row.price_usd * 1_000_000 if row.price_usd is not None else None),
        _log(liquidity), _log(volume), _log(row.volume_24h_usd), row.price_change_5m_pct,
        _log(row.holder_count), row.top_holder_pct, _flag(row.mint_authority_revoked),
        _flag(row.freeze_authority_revoked), _flag(None if row.honeypot == 'unknown' else row.honeypot == 'pass'),
        _log(row.sell_count_5m), volume / liquidity if volume is not None and liquidity and liquidity > 0 else None,
    )


def _frame(rows: Sequence[Snapshot]) -> pd.DataFrame:
    return pd.DataFrame.from_records(map(_features, rows), columns=FEATURES).astype(float)


class Scorer:
    def __init__(self, artifact: str):
        self.booster = lgb.Booster(model_str=artifact)
        self._prediction_lock = Lock()

    def many(self, rows: Sequence[Snapshot]) -> list[float]:
        if not rows:
            return []
        features = _frame(rows)
        with self._prediction_lock:
            return self.booster.predict(features, num_threads=1).tolist()

    def __call__(self, row: Snapshot) -> float:
        return self.many([row])[0]


def _has_quote(row: Snapshot) -> bool:
    return all(value is not None and isfinite(value) and value > 0 for value in (row.price_usd, row.liquidity_usd))


def _label_rows(snapshots: Sequence[Snapshot], policy: StrategyConfig) -> list[Label]:
    markets = defaultdict(list)
    for row in snapshots:
        markets[(row.mint, row.pool)].append(row)
    labels = []
    for market in markets.values():
        times = [row.available_at for row in market]
        rugs = [row.available_at for row in market if row.status == 'rugged']
        for signal in market:
            if policy.risk.rejection(signal) is not None:
                continue
            at = signal.available_at
            entry_index = bisect_left(times, at + timedelta(seconds=policy.costs.fill_delay_seconds))
            if entry_index == len(market):
                continue
            entry = market[entry_index]
            if (entry.available_at >= at + timedelta(minutes=policy.costs.entry_timeout_minutes)
                    or policy.risk.rejection(entry) is not None or not _has_quote(entry)):
                continue
            target_time = entry.available_at + LABEL_HORIZON
            rug_index = bisect_left(rugs, entry.available_at)
            if rug_index < len(rugs) and rugs[rug_index] < target_time:
                target_time = rugs[rug_index]
            exit_index = bisect_left(times, target_time, lo=entry_index + 1)
            if exit_index == len(market):
                continue
            exit_row = market[exit_index]
            if exit_row.available_at > target_time + LABEL_TOLERANCE:
                continue
            if exit_row.status == 'rugged':
                labels.append(Label(signal, entry, exit_row, 0))
                continue
            if not _has_quote(exit_row):
                continue
            buy = quote_fill('buy', entry.price_usd, entry.liquidity_usd, policy.position_size_usd, policy.costs,
                             pool_fee_pct=entry.provenance.get('pool_fee_pct'))
            sell = quote_fill('sell', exit_row.price_usd, exit_row.liquidity_usd, buy.quantity, policy.costs,
                              pool_fee_pct=exit_row.provenance.get('pool_fee_pct'))
            labels.append(Label(signal, entry, exit_row, int(sell.settlement_usd - sell.priority_fee_usd > buy.settlement_usd)))
    return sorted(labels, key=lambda label: (label.signal.available_at, label.signal.id or 0))


def _fit(labels: Sequence[Label]):
    features = _frame([label.signal for label in labels])
    return lgb.LGBMClassifier(**TRAINING_PARAMETERS).fit(features, [label.target for label in labels]).booster_


def _metrics(model, labels: Sequence[Label]) -> dict:
    truth = [label.target for label in labels]
    prediction = model.predict(_frame([label.signal for label in labels]), num_threads=1)
    mixed = len(set(truth)) == 2
    return {
        'samples': len(truth), 'positive_rate': sum(truth) / len(truth),
        'auc': float(roc_auc_score(truth, prediction)) if mixed else None,
        'average_precision': float(average_precision_score(truth, prediction)) if mixed else None,
        'brier_score': float(brier_score_loss(truth, prediction)),
    }


def fit_walk_forward(
    snapshots: list[Snapshot], policy: StrategyConfig, *, holdout_after: datetime | None = None,
) -> FitResult:
    if not snapshots:
        raise TrainingError('Collect more observations before training a model.')
    labels = _label_rows(snapshots, policy)
    if len(labels) < 150:
        raise TrainingError('Model training needs at least 150 usable same-pool outcome labels.')
    start = labels[0].signal.available_at
    end = snapshots[-1].available_at + TIME_TICK
    holdout_start = start + (end - start) * 0.8
    if holdout_after is not None:
        holdout_start = max(holdout_start, holdout_after)
    span = holdout_start - start
    training = [label for label in labels if label.exit.available_at < holdout_start]
    holdout = [label for label in labels if holdout_start <= label.signal.available_at < end]
    if len(training) < 100 or len({row.target for row in training}) < 2 or len(holdout) < 30:
        raise TrainingError('Collect enough new labeled observations for a fresh model holdout with at least 30 rows.')

    folds = []
    fold_lineage = []
    for fold_index in range(3):
        test_start = start + span * (0.4 + fold_index * 0.2)
        test_end = holdout_start if fold_index == 2 else start + span * (0.6 + fold_index * 0.2)
        train_rows = [row for row in training if row.exit.available_at < test_start]
        test_rows = [row for row in training if test_start <= row.signal.available_at and row.exit.available_at < test_end]
        if len(train_rows) < 50 or len({row.target for row in train_rows}) < 2 or len(test_rows) < 15:
            continue
        model = _fit(train_rows)
        bounds = {'train_end_at': test_start.isoformat(), 'start_at': test_start.isoformat(), 'end_at': test_end.isoformat()}
        folds.append({**bounds, 'fold': fold_index + 1, 'training_samples': len(train_rows), **_metrics(model, test_rows)})
        fold_lineage.append({**bounds, 'train_signal_ids': [row.signal.id for row in train_rows],
                             'validation_signal_ids': [row.signal.id for row in test_rows]})
    if len(folds) < 2:
        raise TrainingError('Collect a longer contiguous history for at least two chronological validation folds.')
    model = _fit(training)
    out_of_sample = {
        'start_at': holdout_start.isoformat(), 'end_at': end.isoformat(), **_metrics(model, holdout),
    }
    digest = sha256()
    used = training + holdout
    for row in used:
        for snapshot in (row.signal, row.entry, row.exit):
            digest.update(str((snapshot.id, snapshot.as_dict())).encode())
    manifest = {
        'sha256': digest.hexdigest(), 'start_at': start.isoformat(), 'end_at': end.isoformat(),
        'training_labels_until': max(row.exit.available_at for row in training).isoformat(),
        'training_samples': len(training), 'holdout_samples': len(holdout), 'features': list(FEATURES),
        'algorithm': 'LightGBM binary classifier', 'lightgbm_version': lgb.__version__, 'parameters': TRAINING_PARAMETERS,
        'label': 'Positive net 60-minute quoted return after a delayed same-pool entry.',
        'label_horizon_minutes': int(LABEL_HORIZON.total_seconds() / 60),
        'label_quote_tolerance_minutes': int(LABEL_TOLERANCE.total_seconds() / 60),
    }
    lineage = {
        'label_fields': ['signal_snapshot_id', 'entry_snapshot_id', 'exit_snapshot_id', 'positive'],
        'labels': [[row.signal.id, row.entry.id, row.exit.id, row.target] for row in used],
        'training_signal_ids': [row.signal.id for row in training], 'holdout_signal_ids': [row.signal.id for row in holdout],
        'folds': fold_lineage,
    }
    return FitResult(model.model_to_string(), manifest, lineage, folds, out_of_sample)
