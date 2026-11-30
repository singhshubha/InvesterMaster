"""Read-only queries behind /api/signals/* (signals.html).

Reads data/sentiment.db and ml/artifacts/report.json, both written by the ml/ pipeline
(python -m ml.pipeline backfill | train | daily). Opens the database read-only, so the API can
never change what the pipeline logged.
"""
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ml.config import DB_PATH, HISTORY_END, HISTORY_START, REPORT_PATH, TICKERS, UNIVERSE  # noqa: E402


class NotReady(Exception):
    """The pipeline hasn't produced the data this endpoint needs yet."""


def _conn():
    if not DB_PATH.exists():
        raise NotReady('data/sentiment.db not found. Run: python -m ml.pipeline backfill')
    conn = sqlite3.connect(f'file:{DB_PATH}?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _rows(conn, sql, params=()):
    return [dict(r) for r in conn.execute(sql, params)]


def _report():
    if not REPORT_PATH.exists():
        raise NotReady('ml/artifacts/report.json not found. Run: python -m ml.pipeline train')
    return json.loads(REPORT_PATH.read_text())


def _r(v, digits=4):
    return round(v, digits) if isinstance(v, float) else v


def overview():
    with closing(_conn()) as conn:
        as_of = conn.execute('SELECT MAX(as_of_date) FROM predictions').fetchone()[0]
        preds = {r['ticker']: r for r in _rows(conn, (
            'SELECT ticker, as_of_date, target_date, p_up, pred_up, model_version, created_at '
            'FROM predictions WHERE as_of_date = ?'), (as_of,))}
        feat_date = conn.execute('SELECT MAX(date) FROM daily_features').fetchone()[0]
        feats = {r['ticker']: r for r in _rows(conn, (
            'SELECT ticker, date, close, ret_1d, ret_5d, sent_mean, sent_ma7, sent_surprise, n_headlines, has_news '
            'FROM daily_features WHERE date = ?'), (feat_date,))}
        pending = dict(conn.execute(
            'SELECT ticker, COUNT(*) FROM clean_news WHERE kept = 1 AND trading_day > ? GROUP BY ticker',
            (feat_date,)).fetchall())
        last_checked = {r['ticker']: r for r in _rows(conn, (
            'SELECT p.ticker, p.as_of_date, p.target_date, p.pred_up, o.actual_up, o.actual_ret, o.correct '
            'FROM predictions p JOIN prediction_outcomes o ON o.prediction_id = p.id '
            'WHERE p.as_of_date = (SELECT MAX(p2.as_of_date) FROM predictions p2 '
            '  JOIN prediction_outcomes o2 ON o2.prediction_id = p2.id WHERE p2.ticker = p.ticker)'))}
        n, right, since = conn.execute(
            'SELECT COUNT(*), COALESCE(SUM(o.correct), 0), MIN(p.as_of_date) FROM prediction_outcomes o '
            'JOIN predictions p ON p.id = o.prediction_id').fetchone()
        sources = _rows(conn, 'SELECT origin, COUNT(*) AS headlines, MAX(fetched_at) AS last_fetched '
                              'FROM raw_news GROUP BY origin ORDER BY origin')
        last_run = conn.execute("SELECT command, finished_at, status FROM pipeline_runs "
                                "WHERE command = 'daily' ORDER BY id DESC LIMIT 1").fetchone()

    try:
        deployed = _report().get('deployed')
    except NotReady:
        deployed = None
    tickers = []
    for t in TICKERS:
        name, sector, _ = UNIVERSE[t]
        f, p = feats.get(t), preds.get(t)
        tickers.append({
            'ticker': t, 'name': name, 'sector': sector,
            'features': {k: _r(v) for k, v in f.items() if k != 'ticker'} if f else None,
            'prediction': {k: _r(v) for k, v in p.items() if k != 'ticker'} if p else None,
            'pending_headlines': int(pending.get(t, 0)),
            'last_checked': {k: _r(v) for k, v in last_checked[t].items() if k != 'ticker'} if t in last_checked else None,
        })
    return {
        'features_date': feat_date, 'as_of': as_of, 'target': next(iter(preds.values()))['target_date'] if preds else None,
        'tickers': tickers, 'deployed': deployed, 'sources': sources,
        'track_record': {'checked': n, 'correct': right, 'hit_rate': round(right / n, 4) if n else None, 'since': since},
        'last_daily_run': dict(last_run) if last_run else None,
    }


def ticker_detail(ticker, start=None, end=None, limit=250):
    ticker = ticker.upper()
    if ticker not in TICKERS:
        raise ValueError(f'Unknown ticker "{ticker}".')
    with closing(_conn()) as conn:
        if start or end:
            series = _rows(conn, (
                'SELECT date, close, ret_1d, sent_mean, sent_ma7, n_headlines, has_news FROM daily_features '
                'WHERE ticker = ? AND date >= ? AND date <= ? ORDER BY date'), (ticker, start or '0000', end or '9999'))
        else:
            series = _rows(conn, (
                'SELECT * FROM (SELECT date, close, ret_1d, sent_mean, sent_ma7, n_headlines, has_news FROM daily_features '
                'WHERE ticker = ? ORDER BY date DESC LIMIT ?) ORDER BY date'), (ticker, limit))
        last_day = series[-1]['date'] if series else '9999'
        headlines = _rows(conn, (
            'SELECT c.headline, c.source, c.origin, c.published_et, c.time_precision, c.trading_day, '
            's.score, s.label, r.url FROM clean_news c JOIN scored_news s ON s.raw_id = c.raw_id '
            'JOIN raw_news r ON r.id = c.raw_id WHERE c.ticker = ? AND c.kept = 1 AND c.trading_day <= ? '
            'ORDER BY c.published_utc DESC LIMIT 40'),
            (ticker, last_day if (start or end) else '9999'))
        predictions = _rows(conn, (
            'SELECT p.as_of_date, p.target_date, p.p_up, p.pred_up, p.model_version, o.actual_ret, o.actual_up, o.correct '
            'FROM predictions p LEFT JOIN prediction_outcomes o ON o.prediction_id = p.id '
            'WHERE p.ticker = ? ORDER BY p.as_of_date DESC LIMIT 60'), (ticker,))
        filters = dict(conn.execute(
            "SELECT COALESCE(drop_reason, 'kept'), COUNT(*) FROM clean_news WHERE ticker = ? GROUP BY 1", (ticker,)).fetchall())
    name, sector, _ = UNIVERSE[ticker]
    return {'ticker': ticker, 'name': name, 'sector': sector,
            'series': [{k: _r(v, 5) for k, v in s.items()} for s in series],
            'headlines': [{k: _r(v) for k, v in h.items()} for h in headlines],
            'predictions': [{k: _r(v) for k, v in p.items()} for p in predictions],
            'filter_counts': filters, 'history_window': [HISTORY_START, HISTORY_END]}


def report():
    rep = _report()
    for variant in rep.get('walk_forward', {}).values():
        for res in variant.values():
            res['folds'] = [{'fold': f['fold'], 'roc_auc': f['roc_auc'], 'n': f['n']} for f in res.get('folds', [])]
    return rep
