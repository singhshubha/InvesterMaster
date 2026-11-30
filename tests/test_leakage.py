"""Features on row t must not change when anything after t changes. Labels must."""
import numpy as np
import pandas as pd
import pytest

from ml import market_calendar as mc
from ml.features import LABELS, PRICE_FEATURES, SENTIMENT_FEATURES, adjusted_prices, build_features
from ml.modeling import holdout_split, walk_forward_folds

FEATURES = PRICE_FEATURES + SENTIMENT_FEATURES


def synthetic(n=80, seed=0):
    rng = np.random.default_rng(seed)
    days = mc.sessions('2023-01-03')[:n]
    prices, sent = [], []
    for ticker in ['AAA', 'BBB', 'SPY']:
        close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
        for d, c in zip(days, close):
            prices.append({'ticker': ticker, 'date': d.strftime('%Y-%m-%d'), 'open': c, 'high': c, 'low': c,
                           'close': c, 'adj_close': c, 'volume': int(rng.integers(1e5, 1e6)), 'dividends': 0.0,
                           'splits': 0.0, 'fetched_at': '2024-01-01T00:00:00Z'})
        if ticker != 'SPY':
            has = rng.random(n) < 0.6
            mean = np.where(has, rng.uniform(-1, 1, n), 0.0)
            for d, h, m in zip(days, has, mean):
                sent.append({'ticker': ticker, 'date': d.strftime('%Y-%m-%d'), 'sent_mean': m, 'sent_max': m,
                             'sent_min': m, 'n_headlines': int(h) * 3, 'share_neg': float(m < 0) * h,
                             'has_news': int(h)})
    return pd.DataFrame(prices), pd.DataFrame(sent), days


@pytest.mark.parametrize('cut', [30, 45, 60])
def test_features_ignore_the_future(cut):
    prices, sent, days = synthetic()
    t = days[cut].strftime('%Y-%m-%d')
    base = build_features(prices, sent, tickers=['AAA', 'BBB'])

    rng = np.random.default_rng(1)
    p2, s2 = prices.copy(), sent.copy()
    future_p, future_s = p2['date'] > t, s2['date'] > t
    p2.loc[future_p, 'close'] *= rng.uniform(0.5, 1.5, future_p.sum())
    p2.loc[future_p, 'volume'] *= 7
    s2.loc[future_s, 'sent_mean'] = rng.uniform(-1, 1, future_s.sum())
    moved = build_features(p2, s2, tickers=['AAA', 'BBB'])

    upto = base['date'] <= t
    pd.testing.assert_frame_equal(base.loc[upto, FEATURES].reset_index(drop=True),
                                  moved.loc[upto, FEATURES].reset_index(drop=True))
    # ...while the label on day t does look one session ahead.
    on_t = base['date'] == t
    assert not np.allclose(base.loc[on_t, 'ret_next'].values, moved.loc[on_t, 'ret_next'].values)


def test_label_is_next_close_vs_today():
    prices, sent, _ = synthetic()
    f = build_features(prices, sent, tickers=['AAA'])
    closes = prices[prices['ticker'] == 'AAA']['close'].values
    np.testing.assert_allclose(f['ret_next'].values[:-1], closes[1:] / closes[:-1] - 1)
    assert np.isnan(f['ret_next'].values[-1])  # the latest row has no label yet
    assert set(LABELS) <= set(f.columns)


def test_small_moves_are_unlabelled_in_minmove_variant():
    prices, sent, _ = synthetic()
    f = build_features(prices, sent, tickers=['AAA'])
    small = f['ret_next'].abs() < 0.002
    assert f.loc[small, 'up_next_minmove'].isna().all()
    assert f.loc[~small & f['ret_next'].notna(), 'up_next_minmove'].notna().all()


def test_split_fetched_before_split_is_rescaled():
    # Rows fetched before a 3:1 split are on the old scale; the split-day return must be ~0, not -67%.
    rows = [
        ('2024-02-21', 175.0, 0.0, '2024-02-21T22:00:00Z'),
        ('2024-02-22', 176.0, 0.0, '2024-02-22T22:00:00Z'),
        ('2024-02-23', 177.0, 0.0, '2024-02-23T22:00:00Z'),
        ('2024-02-26', 59.2, 3.0, '2024-02-26T22:00:00Z'),
        ('2024-02-27', 59.6, 0.0, '2024-02-27T22:00:00Z'),
    ]
    raw = pd.DataFrame([{'date': d, 'close': c, 'splits': s, 'fetched_at': f, 'dividends': 0.0, 'volume': 1000}
                        for d, c, s, f in rows])
    adj = adjusted_prices(raw)
    ret = adj['close'].pct_change()
    assert abs(ret.iloc[3]) < 0.01
    assert adj['close'].iloc[0] == pytest.approx(175.0 / 3)


def test_walk_forward_train_is_strictly_before_test_with_purge():
    days = pd.Series(mc.sessions('2022-01-03', '2023-12-29'))
    dates = pd.Series(np.repeat(days.values, 2))
    for _, train, test in walk_forward_folds(dates):
        last_train, first_test = dates[train].max(), dates[test].min()
        sessions = days[(days > last_train) & (days < first_test)]
        assert last_train < first_test and len(sessions) == 1  # exactly one purged session
    train, test = holdout_split(dates)
    assert dates[train].max() < dates[test].min()
    assert not (train & test).any()
