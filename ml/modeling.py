"""Phases 7-9: time-based splits, models, evaluation, explanation.

    python -m ml.pipeline train

Split (never shuffled):
    development  HISTORY_START .. day before HOLDOUT_START
        walk-forward: expanding window, one-month test folds from FIRST_TEST_MONTH; the last
        session before each fold is purged from training, because its label is the fold's
        first move.
    hold-out     HOLDOUT_START .. HISTORY_END, scored once by models trained on all of development.

Models: always-up and same-as-today baselines, logistic regression, random forest, and
histogram gradient boosting (sklearn's XGBoost-style learner). Each learner is run on price-only
and price+sentiment features, for the plain label and for the label that ignores moves < 0.2%.
Writes ml/artifacts/report.json and the deployed model ml/artifacts/model.joblib.
"""
import json
import warnings
from datetime import datetime, timezone

import joblib
import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, ClassifierMixin
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import balanced_accuracy_score, log_loss, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from ml.config import (ARTIFACTS_DIR, FINBERT_MODEL, HISTORY_END, HISTORY_START, HOLDOUT_START, MIN_MOVE,
                       RANDOM_SEED, REPORT_PATH, TICKERS, TRANSACTION_COST_BPS, UNIVERSE)
from ml.features import PRICE_FEATURES, SENTIMENT_FEATURES

FEATURE_SETS = {'price': PRICE_FEATURES, 'price_sentiment': PRICE_FEATURES + SENTIMENT_FEATURES}
LABEL_VARIANTS = {'all_moves': 'up_next', 'ignore_small_moves': 'up_next_minmove'}
BASELINES = ['always_up', 'same_as_today']
LEARNERS = ['logistic_regression', 'random_forest', 'gradient_boosting']
FIRST_TEST_MONTH = '2022-07-01'
PURGE_SESSIONS = 1
N_BOOT = 1000
MODEL_PATH = ARTIFACTS_DIR / 'model.joblib'


class AlwaysUp(BaseEstimator, ClassifierMixin):
    """Baseline: always predicts up. Its probability is the training share of up days."""

    def fit(self, X, y):
        self.p_ = float(np.mean(y))
        self.classes_ = np.array([0, 1])
        return self

    def predict_proba(self, X):
        p = np.full(len(X), self.p_)
        return np.column_stack([1 - p, p])

    def predict(self, X):
        return np.ones(len(X), dtype=int)


class SameAsToday(BaseEstimator, ClassifierMixin):
    """Baseline: tomorrow moves the way today did. Probability = training P(up | today's sign)."""

    def fit(self, X, y):
        up, y = np.asarray(X['ret_1d']) > 0, np.asarray(y)
        self.p_up_, self.p_down_ = float(y[up].mean()), float(y[~up].mean())
        self.classes_ = np.array([0, 1])
        return self

    def predict_proba(self, X):
        p = np.where(np.asarray(X['ret_1d']) > 0, self.p_up_, self.p_down_)
        return np.column_stack([1 - p, p])

    def predict(self, X):
        return (np.asarray(X['ret_1d']) > 0).astype(int)


def make_model(name):
    if name == 'always_up':
        return AlwaysUp()
    if name == 'same_as_today':
        return SameAsToday()
    if name == 'logistic_regression':
        return make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=2000))
    if name == 'random_forest':
        return RandomForestClassifier(n_estimators=400, max_depth=5, min_samples_leaf=50, max_features='sqrt',
                                      n_jobs=-1, random_state=RANDOM_SEED)
    if name == 'gradient_boosting':
        return HistGradientBoostingClassifier(max_depth=3, learning_rate=0.03, max_iter=200, min_samples_leaf=100,
                                              l2_regularization=1.0, random_state=RANDOM_SEED)
    raise ValueError(name)


# ---------------------------------------------------------------------------
# Data and splits
# ---------------------------------------------------------------------------

def load_dataset(conn):
    df = pd.read_sql('SELECT * FROM daily_features', conn)
    df = df[df['ticker'].isin(TICKERS) & (df['date'] >= HISTORY_START) & (df['date'] <= HISTORY_END)]
    df = df.dropna(subset=PRICE_FEATURES + SENTIMENT_FEATURES + ['ret_next', 'up_next'])
    df['date'] = pd.to_datetime(df['date'])
    return df.sort_values(['date', 'ticker']).reset_index(drop=True)


def _train_end(sessions, first_test_day):
    """Exclusive end of training: drop the PURGE_SESSIONS sessions right before the test period."""
    pos = np.searchsorted(sessions, np.datetime64(first_test_day))
    return sessions[max(pos - PURGE_SESSIONS, 0)]


def walk_forward_folds(dates):
    sessions = np.sort(dates.unique())
    starts = pd.date_range(FIRST_TEST_MONTH, HOLDOUT_START, freq='MS')
    folds = []
    for a, b in zip(starts[:-1], starts[1:]):
        test = ((dates >= a) & (dates < b)).values
        if test.any():
            folds.append((a.strftime('%Y-%m'), (dates < _train_end(sessions, a)).values, test))
    return folds


def holdout_split(dates):
    sessions = np.sort(dates.unique())
    return (dates < _train_end(sessions, pd.Timestamp(HOLDOUT_START))).values, (dates >= HOLDOUT_START).values


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def fit_predict(name, features, train, test, label):
    model = make_model(name)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        model.fit(train[features], train[label].astype(int))
        p = model.predict_proba(test[features])[:, 1]
        hard = model.predict(test[features]) if name in BASELINES else (p >= 0.5).astype(int)
    return model, p, hard


def metrics(y, p, hard):
    y = np.asarray(y).astype(int)
    two_classes = len(np.unique(y)) > 1
    return {
        'n': int(len(y)),
        'base_rate': round(float(y.mean()), 4),
        'accuracy': round(float((hard == y).mean()), 4),
        'balanced_accuracy': round(float(balanced_accuracy_score(y, hard)), 4) if two_classes else None,
        'roc_auc': round(float(roc_auc_score(y, p)), 4) if two_classes else None,
        'log_loss': round(float(log_loss(y, np.clip(p, 1e-6, 1 - 1e-6), labels=[0, 1])), 4),
        'share_predicted_up': round(float(np.mean(hard)), 4),
    }


def date_bootstrap(dates, stat, n=N_BOOT, seed=RANDOM_SEED):
    """95% interval of stat(idx) when whole trading days are resampled: rows on the same day are
    correlated (they share the market move), so resampling rows would overstate confidence."""
    rng = np.random.default_rng(seed)
    codes, uniq = pd.factorize(pd.Series(dates))
    groups = [np.flatnonzero(codes == i) for i in range(len(uniq))]
    vals = []
    for _ in range(n):
        idx = np.concatenate([groups[i] for i in rng.integers(0, len(groups), len(groups))])
        vals.append(stat(idx))
    lo, hi = np.nanpercentile(vals, [2.5, 97.5])
    return [round(float(lo), 4), round(float(hi), 4)]


def safe_auc(y, p):
    return roc_auc_score(y, p) if len(np.unique(y)) > 1 else np.nan


# ---------------------------------------------------------------------------
# Backtest
# ---------------------------------------------------------------------------

def backtest(test, p, cost_bps=TRANSACTION_COST_BPS):
    """Long/flat, equal capital per ticker: hold a ticker from close t to close t+1 when p >= 0.5.
    Cost is charged on every change in a ticker's position (entering or leaving). The benchmark
    holds every ticker equally, paying the entry cost once."""
    d = pd.DataFrame({'date': test['date'].values, 'ticker': test['ticker'].values,
                      'pos': (np.asarray(p) >= 0.5).astype(float), 'ret': test['ret_next'].values})
    pos = d.pivot(index='date', columns='ticker', values='pos')
    ret = d.pivot(index='date', columns='ticker', values='ret')
    n = ret.notna().sum(axis=1)
    pos = pos.where(ret.notna(), 0.0).fillna(0.0)
    turnover = (pos - pos.shift(1).fillna(0.0)).abs().sum(axis=1) / n
    cost = cost_bps / 1e4
    strat = (pos * ret.fillna(0.0)).sum(axis=1) / n - cost * turnover
    hold = ret.mean(axis=1)
    hold.iloc[0] -= cost
    return strat, hold, turnover, pos.sum(axis=1) / n


def perf(r, exposure=None, turnover=None):
    r = r.dropna()
    eq = (1 + r).cumprod()
    total = float(eq.iloc[-1] - 1)
    sd = float(r.std())
    out = {
        'days': int(len(r)),
        'total_return': round(total, 4),
        'annual_return': round(float((1 + total) ** (252 / len(r)) - 1), 4),
        'annual_volatility': round(sd * np.sqrt(252), 4),
        'sharpe': round(float(r.mean() / sd * np.sqrt(252)), 3) if sd > 0 else None,
        'max_drawdown': round(float((eq / eq.cummax() - 1).min()), 4),
    }
    if exposure is not None:
        out['avg_exposure'] = round(float(exposure.mean()), 4)
    if turnover is not None:
        out['avg_daily_turnover'] = round(float(turnover.mean()), 4)
    return out


# ---------------------------------------------------------------------------
# Explanation
# ---------------------------------------------------------------------------

def logistic_coefficients(model, features):
    coefs = model[-1].coef_[0]
    order = np.argsort(-np.abs(coefs))
    return [{'feature': features[i], 'coef': round(float(coefs[i]), 4)} for i in order]


def shap_importance(model, X, max_rows=2000):
    try:
        import shap
        sample = X.sample(min(max_rows, len(X)), random_state=RANDOM_SEED)
        values = shap.TreeExplainer(model).shap_values(sample)
        values = values[1] if isinstance(values, list) else values
        if values.ndim == 3:
            values = values[:, :, 1]
        imp = np.abs(values).mean(axis=0)
        order = np.argsort(-imp)
        return [{'feature': X.columns[i], 'mean_abs_shap': round(float(imp[i]), 5)} for i in order]
    except Exception as e:  # shap is optional: report why it is missing instead of failing the run
        return [{'error': f'{type(e).__name__}: {e}'}]


def information_coefficients(df):
    """Rank correlation of a day's mean sentiment with the previous, same and next day's return,
    on days with news. Shows whether the news is reacting to moves or anticipating them."""
    d = df.assign(prev_ret=df.groupby('ticker')['ret_1d'].shift(1))
    news = d[d['has_news'] == 1]
    out = {'rows_with_news': int(len(news))}
    for name, col in [('previous_day_return', 'prev_ret'), ('same_day_return', 'ret_1d'), ('next_day_return', 'ret_next')]:
        x, y = news['sent_mean'].values, news[col].values
        ok = ~np.isnan(y)
        rho = lambda i: pd.Series(x[ok][i]).corr(pd.Series(y[ok][i]), method='spearman')
        out[name] = {'spearman': round(float(rho(np.arange(ok.sum()))), 4),
                     'ci': date_bootstrap(news['date'].values[ok], rho, n=300)}
    return out


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------

def coverage(conn, df):
    news = pd.read_sql('SELECT ticker, trading_day, origin, kept, drop_reason FROM clean_news '
                       'WHERE trading_day BETWEEN ? AND ?', conn, params=(HISTORY_START, HISTORY_END))
    reasons = news['drop_reason'].fillna('kept').value_counts().to_dict()
    kept = news[news['kept'] == 1]
    by_origin = kept['origin'].value_counts().to_dict()
    rows = []
    for t in TICKERS:
        d = df[df['ticker'] == t]
        rows.append({'ticker': t, 'name': UNIVERSE[t][0], 'sector': UNIVERSE[t][1], 'sessions': int(len(d)),
                     'sessions_with_news': int(d['has_news'].sum()),
                     'share_with_news': round(float(d['has_news'].mean()), 3) if len(d) else 0.0,
                     'headlines': int((kept['ticker'] == t).sum())})
    return {'filter_counts': {k: int(v) for k, v in reasons.items()},
            'kept_by_origin': {k: int(v) for k, v in by_origin.items()}, 'tickers': rows}


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

def run(conn):
    df = load_dataset(conn)
    dates = df['date']
    folds = walk_forward_folds(dates)
    tr_mask, ho_mask = holdout_split(dates)
    report = {
        'generated_at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'setup': {
            'tickers': TICKERS, 'history': [HISTORY_START, HISTORY_END], 'holdout_start': HOLDOUT_START,
            'first_walk_forward_test_month': FIRST_TEST_MONTH, 'walk_forward_folds': [f[0] for f in folds],
            'purge_sessions': PURGE_SESSIONS, 'rows': int(len(df)), 'holdout_rows': int(ho_mask.sum()),
            'min_move': MIN_MOVE, 'transaction_cost_bps': TRANSACTION_COST_BPS, 'sentiment_model': FINBERT_MODEL,
            'price_features': PRICE_FEATURES, 'sentiment_features': SENTIMENT_FEATURES, 'bootstrap_draws': N_BOOT,
        },
        'coverage': coverage(conn, df),
        'walk_forward': {}, 'holdout': {}, 'sentiment_effect': {}, 'backtest': {}, 'explain': {},
    }
    holdout_preds = {}
    oof_auc = {}

    for variant, label in LABEL_VARIANTS.items():
        usable = df[label].notna().values
        report['walk_forward'][variant] = {}
        report['holdout'][variant] = {}
        runs = [(m, 'price') for m in BASELINES] + [(m, fs) for m in LEARNERS for fs in FEATURE_SETS]
        for name, fs in runs:
            feats = FEATURE_SETS[fs]
            key = name if name in BASELINES else f'{name}:{fs}'
            # Walk-forward over development
            oof_p, oof_y, oof_hard, oof_dates, per_fold = [], [], [], [], []
            for fold_name, train_m, test_m in folds:
                train, test = df[train_m & usable], df[test_m & usable]
                _, p, hard = fit_predict(name, feats, train, test, label)
                per_fold.append({'fold': fold_name} | metrics(test[label], p, hard))
                oof_p.append(p); oof_y.append(test[label].values); oof_hard.append(hard); oof_dates.append(test['date'].values)
            oof_p, oof_y, oof_hard = np.concatenate(oof_p), np.concatenate(oof_y), np.concatenate(oof_hard)
            pooled = metrics(oof_y, oof_p, oof_hard)
            fold_auc = [f['roc_auc'] for f in per_fold if f['roc_auc'] is not None]
            pooled['fold_auc_mean'] = round(float(np.mean(fold_auc)), 4)
            pooled['fold_auc_std'] = round(float(np.std(fold_auc)), 4)
            pooled['folds_auc_above_half'] = int(sum(a > 0.5 for a in fold_auc))
            report['walk_forward'][variant][key] = {'pooled': pooled, 'folds': per_fold}
            oof_auc[(variant, key)] = (oof_y, oof_p, np.concatenate(oof_dates))

            # Hold-out
            train, test = df[tr_mask & usable], df[ho_mask & usable]
            model, p, hard = fit_predict(name, feats, train, test, label)
            m = metrics(test[label], p, hard)
            y = test[label].values.astype(int)
            m['roc_auc_ci'] = date_bootstrap(test['date'].values, lambda i: safe_auc(y[i], p[i]))
            m['balanced_accuracy_ci'] = date_bootstrap(
                test['date'].values, lambda i: balanced_accuracy_score(y[i], hard[i]) if len(np.unique(y[i])) > 1 else np.nan)
            report['holdout'][variant][key] = m
            holdout_preds[(variant, key)] = (test, p, model)

            if variant == 'all_moves':
                strat, hold, turnover, exposure = backtest(test, p)
                report['backtest'][key] = perf(strat, exposure, turnover)
                report['backtest'].setdefault('buy_and_hold', perf(hold))

        # Does sentiment help? Paired comparison on the same rows, same day-resampling.
        report['sentiment_effect'][variant] = {}
        for name in LEARNERS:
            test, p_sent, _ = holdout_preds[(variant, f'{name}:price_sentiment')]
            _, p_price, _ = holdout_preds[(variant, f'{name}:price')]
            y = test[label].values.astype(int)
            diff = lambda i: safe_auc(y[i], p_sent[i]) - safe_auc(y[i], p_price[i])
            wy, wp_s, wd = oof_auc[(variant, f'{name}:price_sentiment')]
            _, wp_p, _ = oof_auc[(variant, f'{name}:price')]
            report['sentiment_effect'][variant][name] = {
                'holdout_auc_delta': round(float(diff(np.arange(len(y)))), 4),
                'holdout_auc_delta_ci': date_bootstrap(test['date'].values, diff),
                'walk_forward_auc_delta': round(float(safe_auc(wy, wp_s) - safe_auc(wy, wp_p)), 4),
                'walk_forward_auc_delta_ci': date_bootstrap(
                    wd, lambda i: safe_auc(wy[i], wp_s[i]) - safe_auc(wy[i], wp_p[i])),
            }

    # Explanations of the hold-out models (price + sentiment, plain label)
    test, _, lr = holdout_preds[('all_moves', 'logistic_regression:price_sentiment')]
    report['explain']['logistic_regression_coefficients'] = logistic_coefficients(lr, FEATURE_SETS['price_sentiment'])
    _, _, gb = holdout_preds[('all_moves', 'gradient_boosting:price_sentiment')]
    report['explain']['gradient_boosting_shap'] = shap_importance(gb, test[FEATURE_SETS['price_sentiment']])
    _, _, rf = holdout_preds[('all_moves', 'random_forest:price_sentiment')]
    report['explain']['random_forest_shap'] = shap_importance(rf, test[FEATURE_SETS['price_sentiment']])

    report['information_coefficients'] = information_coefficients(df)

    # Deployed model: the learner with the best mean per-fold walk-forward AUC on price +
    # sentiment (chosen without looking at the hold-out), refit on all labelled history. The
    # per-fold mean is used because pooling folds lets month-to-month base-rate drift pose as skill.
    wf = report['walk_forward']['all_moves']
    best = max(LEARNERS, key=lambda n: wf[f'{n}:price_sentiment']['pooled']['fold_auc_mean'])
    feats = FEATURE_SETS['price_sentiment']
    final = make_model(best)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        final.fit(df[feats], df['up_next'].astype(int))
    version = f"{best}-price_sentiment-{df['date'].max():%Y%m%d}"
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    joblib.dump({'model': final, 'features': feats, 'version': version, 'learner': best,
                 'trained_through': df['date'].max().strftime('%Y-%m-%d')}, MODEL_PATH)

    test, p, _ = holdout_preds[('all_moves', f'{best}:price_sentiment')]
    _, p_price, _ = holdout_preds[('all_moves', f'{best}:price')]
    strat, hold, _, _ = backtest(test, p)
    strat_price, _, _, _ = backtest(test, p_price)
    report['deployed'] = {'learner': best, 'version': version, 'feature_set': 'price_sentiment',
                          'selected_by': 'highest mean per-fold walk-forward ROC AUC (development period only)',
                          'trained_through': df['date'].max().strftime('%Y-%m-%d')}
    report['equity_curve'] = {
        'dates': [d.strftime('%Y-%m-%d') for d in strat.index],
        'strategy': [round(float(v), 5) for v in (1 + strat).cumprod()],
        'strategy_price_only': [round(float(v), 5) for v in (1 + strat_price).cumprod()],
        'buy_and_hold': [round(float(v), 5) for v in (1 + hold).cumprod()],
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2))
    return report
