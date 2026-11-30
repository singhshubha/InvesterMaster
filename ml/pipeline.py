"""Command line entry point for the sentiment pipeline.

    python -m ml.pipeline backfill      # once: prices, FNSPID history, NYT archive, live news -> features
    python -m ml.pipeline train         # walk-forward + hold-out evaluation; writes report + model
    python -m ml.pipeline collect-news  # live news only (run a few times during the session)
    python -m ml.pipeline daily         # after the close: fetch, clean, score, aggregate, predict, check
    python -m ml.pipeline status        # table counts and the latest predictions

Keys are read from server/.env: NYT_API_KEY (New York Times Archive API) and, optionally,
NEWSAPI_KEY. yfinance news needs no key.
"""
import argparse
import json
import traceback
from datetime import datetime, timezone

import pandas as pd
from dotenv import load_dotenv

from ml import aggregate, clean, db, features, ingest, predict, sentiment
from ml.config import HISTORY_START, MARKET_TZ, ROOT

load_dotenv(ROOT / 'server' / '.env')


def _now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def months_between(start, end):
    return [(p.year, p.month) for p in pd.period_range(pd.Timestamp(start), pd.Timestamp(end), freq='M')]


def live_nyt_months():
    """The current month, plus last month during the first days of a month (late additions)."""
    today = pd.Timestamp.now(tz=MARKET_TZ)
    start = today - pd.Timedelta(days=5)
    return months_between(start.strftime('%Y-%m-01'), today.strftime('%Y-%m-%d'))


def rebuild(conn):
    """Derived tables, in order. Scoring only touches headlines that have no score yet."""
    cleaned = clean.build_clean_news(conn)
    scored = sentiment.score_new_headlines(conn)
    daily = aggregate.build_daily_sentiment(conn)
    feats = features.build_daily_features(conn)
    return {'clean_rows': int(len(cleaned)), 'kept': int(cleaned['kept'].sum()) if len(cleaned) else 0,
            'newly_scored': int(scored), 'daily_sentiment_rows': int(len(daily)), 'feature_rows': int(len(feats))}


def cmd_backfill(conn, args):
    out = {'prices': ingest.collect_prices(conn), 'fnspid': ingest.import_fnspid(conn)}
    if not args.skip_nyt:
        out['nyt'] = ingest.collect_nyt_archive(conn, months_between(HISTORY_START, pd.Timestamp.now(tz=MARKET_TZ)))
    out['yfinance'] = ingest.collect_yfinance_news(conn)
    out['newsapi'] = ingest.collect_newsapi_news(conn)
    return out | rebuild(conn)


def cmd_collect_news(conn, args):
    return {'yfinance': ingest.collect_yfinance_news(conn), 'newsapi': ingest.collect_newsapi_news(conn)}


def cmd_daily(conn, args):
    out = {'prices': ingest.collect_prices(conn), 'yfinance': ingest.collect_yfinance_news(conn),
           'newsapi': ingest.collect_newsapi_news(conn), 'nyt': ingest.collect_nyt_archive(conn, live_nyt_months())}
    out |= rebuild(conn)
    out['outcomes_checked'] = predict.check_outcomes(conn)
    preds = predict.predict_latest(conn)
    out['predictions'] = len(preds)
    if preds:
        out['as_of'], out['target'] = preds[0][0], preds[0][1]
    return out


def cmd_train(conn, args):
    from ml import modeling
    report = modeling.run(conn)
    wf = report['walk_forward']['all_moves']
    ho = report['holdout']['all_moves']
    summary = {k: {'wf_fold_auc': wf[k]['pooled']['fold_auc_mean'], 'holdout_auc': ho[k]['roc_auc'],
                   'holdout_bal_acc': ho[k]['balanced_accuracy']} for k in wf}
    return {'deployed': report['deployed'], 'summary': summary,
            'sentiment_effect': report['sentiment_effect']['all_moves'],
            'information_coefficients': report['information_coefficients']}


def cmd_status(conn, args):
    tables = ['raw_news', 'raw_prices', 'clean_news', 'scored_news', 'daily_sentiment', 'daily_features',
              'predictions', 'prediction_outcomes']
    out = {}
    for t in tables:
        try:
            out[t] = conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]
        except Exception:
            out[t] = None
    out['news_by_origin'] = dict(conn.execute('SELECT origin, COUNT(*) FROM raw_news GROUP BY origin').fetchall())
    out['latest_price_date'] = conn.execute('SELECT MAX(date) FROM raw_prices').fetchone()[0]
    out['latest_predictions'] = [dict(zip(['as_of', 'target', 'ticker', 'p_up'], r)) for r in conn.execute(
        'SELECT as_of_date, target_date, ticker, ROUND(p_up, 3) FROM predictions '
        'WHERE as_of_date = (SELECT MAX(as_of_date) FROM predictions) ORDER BY ticker')]
    return out


COMMANDS = {'backfill': cmd_backfill, 'train': cmd_train, 'collect-news': cmd_collect_news,
            'daily': cmd_daily, 'status': cmd_status}


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m ml.pipeline')
    parser.add_argument('command', choices=COMMANDS)
    parser.add_argument('--skip-nyt', action='store_true', help='backfill without the NYT archive')
    args = parser.parse_args(argv)
    with db.session() as conn:
        run_id = conn.execute('INSERT INTO pipeline_runs (started_at, command, status) VALUES (?, ?, ?)',
                              (_now(), args.command, 'running')).lastrowid
        conn.commit()
        try:
            result = COMMANDS[args.command](conn, args)
            status, detail = 'ok', json.dumps(result, default=str)
        except Exception:
            status, detail = 'error', traceback.format_exc()
            result = None
        conn.execute('UPDATE pipeline_runs SET finished_at = ?, status = ?, detail = ? WHERE id = ?',
                     (_now(), status, detail[:20000], run_id))
        conn.commit()
    print(json.dumps(result, indent=2, default=str) if result is not None else detail)
    if status != 'ok':
        raise SystemExit(1)


if __name__ == '__main__':
    main()
