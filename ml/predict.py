"""Phase 10: daily predictions and next-day checks.

predict_latest(): one prediction per ticker from the latest completed session's features, logged
to the append-only predictions table with the exact feature values used. Re-running the same day
is a no-op (UNIQUE as_of_date, ticker, model_version).

check_outcomes(): once the target session's close is in, record whether the call was right in
prediction_outcomes. Nothing is ever overwritten.
"""
import json
from datetime import datetime, timezone

import joblib
import pandas as pd

from ml import market_calendar as mc
from ml.config import ARTIFACTS_DIR, TICKERS

MODEL_PATH = ARTIFACTS_DIR / 'model.joblib'


def _now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def load_model():
    if not MODEL_PATH.exists():
        raise FileNotFoundError(f'{MODEL_PATH} not found: run `python -m ml.pipeline train` first')
    return joblib.load(MODEL_PATH)


def predict_latest(conn, as_of=None):
    art = load_model()
    feats = pd.read_sql('SELECT * FROM daily_features', conn)
    feats = feats[feats['ticker'].isin(TICKERS)]
    as_of = as_of or feats['date'].max()
    rows = feats[feats['date'] == as_of].dropna(subset=art['features'])
    if rows.empty:
        return []
    p_up = art['model'].predict_proba(rows[art['features']])[:, 1]
    target = mc.next_session(as_of).strftime('%Y-%m-%d')
    created = _now()
    records = [
        (as_of, target, r.ticker, art['version'], 'price_sentiment', float(p), int(p >= 0.5), float(r.close),
         float(r.sent_mean), int(r.n_headlines),
         json.dumps({f: round(float(getattr(r, f)), 6) for f in art['features']}), created)
        for r, p in zip(rows.itertuples(index=False), p_up)
    ]
    conn.executemany(
        'INSERT OR IGNORE INTO predictions (as_of_date, target_date, ticker, model_version, feature_set, p_up, pred_up, '
        'close_as_of, sent_mean, n_headlines, features_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        records)
    conn.commit()
    return records


def check_outcomes(conn):
    pending = pd.read_sql(
        'SELECT p.id, p.ticker, p.as_of_date, p.target_date, p.pred_up FROM predictions p '
        'LEFT JOIN prediction_outcomes o ON o.prediction_id = p.id WHERE o.prediction_id IS NULL', conn)
    if pending.empty:
        return 0
    feats = pd.read_sql('SELECT ticker, date AS as_of_date, ret_next FROM daily_features WHERE ret_next IS NOT NULL', conn)
    bars = pd.read_sql('SELECT ticker, date AS target_date FROM raw_prices', conn)
    done = pending.merge(feats, on=['ticker', 'as_of_date']).merge(bars, on=['ticker', 'target_date'])
    now = _now()
    rows = [(int(r.id), float(r.ret_next), int(r.ret_next > 0), int(int(r.ret_next > 0) == r.pred_up), now)
            for r in done.itertuples(index=False)]
    conn.executemany('INSERT OR IGNORE INTO prediction_outcomes (prediction_id, actual_ret, actual_up, correct, checked_at) '
                     'VALUES (?, ?, ?, ?, ?)', rows)
    conn.commit()
    return len(rows)
