"""Phase 5: one row per ticker per trading day.

sent_mean / sent_max / sent_min over the day's kept headlines, n_headlines, share_neg (share
whose FinBERT argmax is negative). Every session in the ticker's price history gets a row; a
session with no headlines gets sentiment 0 and has_news = 0.
"""
import pandas as pd

from ml.config import FINBERT_MODEL, TICKERS


def build_daily_sentiment(conn, model_name=FINBERT_MODEL):
    news = pd.read_sql(
        'SELECT c.ticker, c.trading_day AS date, s.score, s.label FROM clean_news c '
        'JOIN scored_news s ON s.raw_id = c.raw_id AND s.model = ? WHERE c.kept = 1', conn, params=(model_name,))
    agg = (news.assign(neg=news['label'].eq('negative'))
               .groupby(['ticker', 'date'])
               .agg(sent_mean=('score', 'mean'), sent_max=('score', 'max'), sent_min=('score', 'min'),
                    n_headlines=('score', 'size'), share_neg=('neg', 'mean'))
               .reset_index())
    grid = pd.read_sql('SELECT ticker, date FROM raw_prices WHERE ticker IN (%s)' % ','.join('?' * len(TICKERS)),
                       conn, params=TICKERS)
    # The grid is the ticker's sessions with a price bar. Headlines assigned to a session that has
    # no bar yet (after-close news today -> tomorrow) wait until that bar is collected.
    full = grid.merge(agg, on=['ticker', 'date'], how='left')
    full['has_news'] = full['n_headlines'].notna().astype(int)
    full[['sent_mean', 'sent_max', 'sent_min', 'share_neg']] = full[['sent_mean', 'sent_max', 'sent_min', 'share_neg']].fillna(0.0)
    full['n_headlines'] = full['n_headlines'].fillna(0).astype(int)
    full = full.sort_values(['ticker', 'date'])
    conn.execute('DELETE FROM daily_sentiment')
    conn.executemany(
        'INSERT INTO daily_sentiment (ticker, date, sent_mean, sent_max, sent_min, n_headlines, share_neg, has_news) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        full[['ticker', 'date', 'sent_mean', 'sent_max', 'sent_min', 'n_headlines', 'share_neg', 'has_news']]
        .itertuples(index=False, name=None))
    conn.commit()
    return full
