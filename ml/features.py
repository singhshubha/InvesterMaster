"""Phase 6: labels and features -> daily_features (one row per ticker per session).

Every feature on row t uses data up to and including the close of session t only (trailing
windows, shift(+k) lags). Labels are the only columns that look forward, and they are named
ret_next / up_next* so they can't be confused with features. tests/test_leakage.py checks this
by perturbing everything after t and asserting row t's features don't move.

Returns are total returns: (close_t + dividend_t) / close_{t-1} - 1, so an ex-dividend drop is
not counted as a "down" day.
"""
import numpy as np
import pandas as pd

from ml.config import MARKET_TICKER, MARKET_TZ, MIN_MOVE, TICKERS

PRICE_FEATURES = ['ret_1d', 'ret_5d', 'vol_10d', 'vol_20d', 'volume_ratio_20d', 'spy_ret_1d']
SENTIMENT_FEATURES = ['sent_mean', 'sent_max', 'sent_min', 'log_n_headlines', 'share_neg', 'has_news',
                      'sent_lag1', 'sent_lag2', 'sent_ma3', 'sent_ma7', 'sent_surprise']
LABELS = ['ret_next', 'up_next', 'up_next_minmove']


def adjusted_prices(raw):
    """Put one ticker's append-only bars on a single split scale.

    yfinance prices are split-adjusted as of the moment they were fetched, and raw_prices never
    rewrites old rows. A row fetched before a later split is therefore on the old scale; divide
    it by every split ratio dated after its fetch day.
    """
    raw = raw.sort_values('date').reset_index(drop=True)
    fetch_day = pd.to_datetime(raw['fetched_at'], utc=True).dt.tz_convert(MARKET_TZ).dt.strftime('%Y-%m-%d').values
    factor = np.ones(len(raw))
    for split_day, ratio in raw.loc[raw['splits'].fillna(0) > 0, ['date', 'splits']].itertuples(index=False):
        factor = np.where(fetch_day < split_day, factor * ratio, factor)
    return pd.DataFrame({
        'date': raw['date'].values,
        'close': raw['close'].values / factor,
        'dividend': raw['dividends'].fillna(0).values / factor,
        'volume': raw['volume'].astype(float).values * factor,
    })


def price_features(bars):
    """bars: adjusted_prices() output for one ticker. Returns features + forward labels."""
    df = bars.copy()
    ret = (df['close'] + df['dividend']) / df['close'].shift(1) - 1
    log_ret = np.log1p(ret)
    df['ret_1d'] = ret
    df['ret_5d'] = np.expm1(log_ret.rolling(5).sum())
    df['vol_10d'] = ret.rolling(10).std()
    df['vol_20d'] = ret.rolling(20).std()
    df['volume_ratio_20d'] = df['volume'] / df['volume'].rolling(20).mean()
    df['ret_next'] = ret.shift(-1)                      # label: the move from close t to close t+1
    return df


def sentiment_features(sent):
    """sent: daily_sentiment rows for one ticker, sorted by date (all sessions, zeros on no-news days)."""
    s = sent['sent_mean']
    out = pd.DataFrame({'date': sent['date'].values})
    out['sent_mean'] = s.values
    out['sent_max'] = sent['sent_max'].values
    out['sent_min'] = sent['sent_min'].values
    out['log_n_headlines'] = np.log1p(sent['n_headlines'].values)
    out['share_neg'] = sent['share_neg'].values
    out['has_news'] = sent['has_news'].values
    out['n_headlines'] = sent['n_headlines'].values
    out['sent_lag1'] = s.shift(1).values
    out['sent_lag2'] = s.shift(2).values
    out['sent_ma3'] = s.rolling(3).mean().values
    out['sent_ma7'] = s.rolling(7).mean().values
    out['sent_surprise'] = (s - s.shift(1).rolling(7).mean()).values  # today vs the 7 sessions before it
    return out


def add_labels(df):
    up = (df['ret_next'] > 0).astype(float)
    df['up_next'] = up.where(df['ret_next'].notna())
    df['up_next_minmove'] = up.where(df['ret_next'].abs() >= MIN_MOVE)
    return df


def build_features(prices, sentiment, tickers=None):
    """prices: raw_prices rows; sentiment: daily_sentiment rows. Pure function (no DB)."""
    tickers = tickers or TICKERS
    spy = price_features(adjusted_prices(prices[prices['ticker'] == MARKET_TICKER]))
    spy = spy[['date', 'ret_1d']].rename(columns={'ret_1d': 'spy_ret_1d'})
    frames = []
    for ticker in tickers:
        raw = prices[prices['ticker'] == ticker]
        if raw.empty:
            continue
        df = price_features(adjusted_prices(raw)).merge(spy, on='date', how='left')
        s = sentiment[sentiment['ticker'] == ticker].sort_values('date').reset_index(drop=True)
        df = df.merge(sentiment_features(s), on='date', how='left') if not s.empty else df
        for col in SENTIMENT_FEATURES + ['n_headlines']:
            if col not in df:
                df[col] = 0.0
        df.insert(0, 'ticker', ticker)
        frames.append(add_labels(df))
    out = pd.concat(frames, ignore_index=True)
    return out[['ticker', 'date', 'close', 'n_headlines'] + PRICE_FEATURES + SENTIMENT_FEATURES + LABELS]


def build_daily_features(conn):
    prices = pd.read_sql('SELECT * FROM raw_prices', conn)
    sentiment = pd.read_sql('SELECT * FROM daily_sentiment', conn)
    out = build_features(prices, sentiment)
    out.to_sql('daily_features', conn, if_exists='replace', index=False)
    conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_daily_features ON daily_features(ticker, date)')
    conn.commit()
    return out
