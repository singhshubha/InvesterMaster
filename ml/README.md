# News sentiment → next-day direction

Can the tone of today's headlines tell you whether a stock closes higher tomorrow? This pipeline
scores headlines with FinBERT, combines them with price features, and predicts next-day direction
for 22 stocks. It logs every live prediction and checks it the next day, and the Signals page
(`signals.html`) shows the results.

**Short answer from the data: no, not with date-stamped historical news.** On a six-month hold-out,
no model beat a coin flip, and adding sentiment did not measurably help any model. The diagnostics
below show why, and what the live, exact-timestamp sources are set up to test next.

The rule behind every step: **a feature must be known by 4:00 PM ET on the day it describes, or it is leakage.**

## Pipeline

```mermaid
flowchart LR
    subgraph collect["2 · Collect (append-only tables)"]
        F["FNSPID Nasdaq.com headlines<br/>history, date-stamped"] --> RN[(raw_news)]
        N["NYT Archive API<br/>history + live, exact times"] --> RN
        Y["Yahoo Finance news<br/>live, exact times"] --> RN
        P["yfinance daily bars<br/>22 tickers + SPY"] --> RP[(raw_prices)]
    end
    RN --> C["3 · Clean<br/>US/Eastern · 4 PM rule · relevance<br/>junk · clickbait · dedupe"] --> CN[(clean_news)]
    CN --> S["4 · FinBERT<br/>score = P(pos) − P(neg)"] --> SN[(scored_news)]
    SN --> A["5 · Aggregate<br/>ticker × session"] --> DS[(daily_sentiment)]
    RP --> FE["6 · Features + labels"]
    DS --> FE --> DF[(daily_features)]
    DF --> M["7–9 · Walk-forward · hold-out<br/>backtest · SHAP"] --> R["report.json<br/>model.joblib"]
    DF --> PR["10 · Daily job: predict"] --> PL[(predictions)]
    PL --> O["Next day: check"] --> PO[(prediction_outcomes)]
    PL --> W["signals.html<br/>/api/signals/*"]
```

| Phase | Code | Output |
|---|---|---|
| 1 Scope | `ml/config.py` | 22 tickers, 2022-01-03 → 2023-12-29 history, hold-out from 2023-07-01 |
| 2 Collect | `ml/fetch_fnspid.py`, `ml/ingest.py` | `raw_news`, `raw_prices` (append-only) |
| 3 Clean | `ml/clean.py`, `ml/market_calendar.py` | `clean_news` (every row kept or dropped with a reason) |
| 4 Score | `ml/sentiment.py` | `scored_news` (keyed by headline and model, ready for a second scorer) |
| 5 Aggregate | `ml/aggregate.py` | `daily_sentiment` (every session; no news → 0, `has_news = 0`) |
| 6 Features | `ml/features.py` | `daily_features` |
| 7–9 Models + evaluation | `ml/modeling.py` | `ml/artifacts/report.json`, `ml/artifacts/model.joblib` |
| 10 Deploy | `ml/predict.py`, `ml/pipeline.py`, `server/signals_logic.py`, `js/signals.js` | `predictions`, `prediction_outcomes`, Signals page |

All tables live in `data/sentiment.db` (SQLite).

## Data, and two deviations from the plan

**Historical news: FNSPID, not the Kaggle headlines dataset.** The plan called for the Kaggle "Daily
Financial News for 6000+ Stocks" set (Benzinga, 2009–2020). I profiled it first. It cannot support this
universe: WMT has 10 headlines, COST and ACI have none, and 99% of timestamps carry no time of day.
[FNSPID](https://github.com/Zdong104/FNSPID_Financial_News_Dataset) (Dong et al., 2024, CC BY-NC 4.0)
has Nasdaq.com headlines for most of the universe through 2023. Its news file is 23 GB, but it is
sorted by ticker, so `ml/fetch_fnspid.py` binary-searches it with HTTP range requests and downloads
only the needed ticker blocks (~1.1 GB).

FNSPID still has gaps. It has no KR, JPM, META, JNJ, PG or MCD block. Relevance is decided by the
headline text, not the source's ticker tag, so a headline filed under WMT that names Kroger counts
for KR. All 76 of KR's 2022–2023 headlines come this way, and so do 22% of all kept headlines. It
also matters the other way: 37% of headlines were not about the company they were filed under.

**Second news source: The New York Times.** The NYT Archive API returns every article of a month in
one call, with exact publish times and editor-assigned organization tags. A headline counts for a
company if the headline names it, or if NYT tagged the company and the abstract names it. It needs
a free key (see [Setup](#setup)). It also covers 2024 to today, the gap between FNSPID and the live feed.

**Live news:** Yahoo Finance through yfinance (no key; about 50 recent items per ticker per call),
plus NewsAPI when `NEWSAPI_KEY` is set.

| | Sessions with news, 2022–2023 | Kept headlines |
|---|---|---|
| Best covered (NVDA, TSLA, AAPL, GOOGL) | 82–91% | 1,156–2,127 |
| Retail (WMT, TGT, COST) | 50–71% | 462–776 |
| Thin (KR, ACI, DLTR, TJX) | 11–25% | 76–220 |

Of 89,065 (headline, company) pairs in the window, 21% were kept. The rest were dropped as not
about the company (28,144), junk or templated (19,526), clickbait (17,067), or duplicates (5,601).

## Leakage prevention

| Rule | Where it's enforced | Tested by |
|---|---|---|
| A headline counts for the first session whose close is strictly after it. Before 4 PM ET counts that day; at or after the close, weekends and holidays count for the next session. Early-close days use the real 1 PM close (NYSE calendar from `exchange_calendars`). | `market_calendar.assign_trading_day` | `tests/test_market_calendar.py` (13 cases incl. July 3 and Black Friday early closes) |
| A date-only timestamp can't prove the headline beat the close, so it is treated as arriving after that day's close. All FNSPID rows are handled this way: their time fields are midnight placeholders, and the dataset's UTC conversion is unreliable (a 10:30 −04:00 Benzinga stamp became 06:30 UTC). | `clean.parse_times` | `test_market_calendar.py` |
| Features use trailing windows and positive lags only. Labels are the only forward-looking columns. | `features.py` | `test_leakage.py` perturbs every price and sentiment value after day *t* and asserts that row *t*'s features are unchanged |
| Only bars whose close is 30+ minutes old are stored, so a partial intraday bar is never frozen in. | `ingest.collect_prices` | `test_market_calendar.py` |
| Raw tables are never edited. SQLite triggers abort any UPDATE or DELETE on `raw_news`, `raw_prices`, `predictions` and `prediction_outcomes`. Splits are handled by rescaling rows fetched before a split, not by rewriting them. | `db.py`, `features.adjusted_prices` | `test_clean_and_storage.py`, `test_leakage.py` |
| Time-ordered splits, never shuffled. Walk-forward uses 12 one-month folds (Jul 2022 – Jun 2023) with an expanding window, and the session before each fold is purged because its label is the fold's first move. Scalers are fit inside each training fold. | `modeling.walk_forward_folds` | `test_leakage.py` |
| The hold-out (2023-07-01 → 2023-12-29) is scored once. Model selection for deployment uses walk-forward results only. | `modeling.run` | n/a |
| Live predictions store the exact feature values used and can't be rewritten. Outcomes go in a separate table. | `predict.py` | `test_clean_and_storage.py` |

## Results

All rows are the plain label (up if the next close plus any dividend is above today's), 22 tickers,
hold-out 2023-07-01 → 2023-12-29 (2,772 ticker-days). Confidence intervals resample whole trading
days (1,000 draws), because rows from the same day share the market move. The backtest is long or
flat: equal capital per ticker, held close-to-close when P(up) ≥ 0.5, with 5 bp charged per entry or exit.

| Model | Walk-forward AUC (fold mean ± sd) | Hold-out AUC (95% CI) | Balanced acc. | Log loss | Backtest | Sharpe | Invested |
|---|---|---|---|---|---|---|---|
| Always up | 0.500 ± 0.000 | 0.500 | 50.0% | 0.6928 | +6.8% | 1.17 | 100% |
| Same as today | 0.503 ± 0.029 | 0.502 (0.476–0.528) | 50.2% | 0.6929 | +1.3% | 0.40 | 53% |
| Logistic regression, price | 0.513 ± 0.040 | 0.517 (0.476–0.560) | 50.7% | 0.6921 | +4.9% | 1.07 | 72% |
| **Logistic regression, price + sentiment (deployed)** | 0.511 ± 0.025 | 0.507 (0.476–0.539) | 50.6% | 0.6929 | +5.9% | 1.38 | 57% |
| Random forest, price | 0.500 ± 0.061 | 0.506 (0.471–0.541) | 50.5% | 0.6928 | +4.6% | 0.95 | 78% |
| Random forest, price + sentiment | 0.505 ± 0.056 | 0.495 (0.466–0.526) | 50.6% | 0.6932 | +4.4% | 1.02 | 71% |
| Gradient boosting, price | 0.508 ± 0.075 | 0.491 (0.454–0.527) | 50.3% | 0.6991 | +0.5% | 0.16 | 60% |
| Gradient boosting, price + sentiment | 0.509 ± 0.071 | 0.496 (0.459–0.528) | 50.1% | 0.6981 | +3.7% | 0.91 | 62% |
| Equal-weight buy and hold | | | | | +6.8% | 1.17 | 100% |

**Key experiment: price + sentiment vs. price only** (paired, same rows):

| Learner | Hold-out ΔAUC (95% CI) | Walk-forward ΔAUC (95% CI) |
|---|---|---|
| Logistic regression | −0.010 (−0.040 to +0.019) | +0.003 (−0.012 to +0.018) |
| Random forest | −0.011 (−0.036 to +0.015) | −0.001 (−0.012 to +0.012) |
| Gradient boosting | +0.005 (−0.014 to +0.022) | −0.003 (−0.011 to +0.007) |

Every interval includes zero. Ignoring moves under 0.2% (2,395 hold-out rows) doesn't change the
picture: the best hold-out AUC is 0.520 (0.475–0.567), and every sentiment effect still includes zero.

**Why sentiment doesn't help here.** On days with news, a day's mean sentiment has Spearman
ρ = **0.115** (0.086–0.141) with the *previous* day's return, 0.003 with the same day's, and **0.015**
(−0.013 to 0.042) with the *next* day's, the one being predicted. The headlines mostly describe
moves that already happened. Because FNSPID only gives dates, the 4 PM rule pushes each headline to
the session after its date, and by then the move is already in the price.

**Explanation.** The deployed logistic regression's standardized coefficients are all under 0.11 in
absolute value, so the model is close to a constant. The largest are the most negative headline of
the day (`sent_min`, +0.105), SPY's return (+0.069) and `has_news` (+0.053). SHAP on gradient boosting
ranks SPY's same-day return first (mean |SHAP| 0.100), then `sent_min` (0.036) and the 5-day return (0.031).

**Backtest.** No strategy beat holding everything (+6.8%). The best risk-adjusted one (Sharpe
1.38 vs 1.17) got there by being invested 57% of the time in a rising market. That is a 126-day
sample and one of 8 configurations, so I don't read it as skill.

## Limitations

- **Timestamps.** Historical news has dates, not times. That blunts the same-day signal this
  design is built to capture, and it is the main reason for the null result. The NYT and live
  sources have exact times, so the same experiment can be re-run on them.
- **Coverage is uneven and source-biased.** Judging by the headlines, Nasdaq.com syndication is
  heavy on Zacks- and Motley Fool-style pieces. KR, ACI, DLTR and TJX have news on only 11–25% of
  sessions, and all of KR's comes from headlines filed under other tickers.
- **Distribution shift in deployment.** The model was trained on 2022–2023 FNSPID headlines and
  is served on Yahoo Finance (and NYT) headlines from 2026. Daily headline counts are higher live.
  The 3- and 7-session sentiment features need a week of live collection to warm up.
- **One hold-out regime** (H2 2023, a rally into year-end), 22 large caps chosen in 2026
  (survivorship), and 16 model/feature/label configurations compared, so treat any single good
  number with suspicion.
- **Execution.** The backtest trades at the close using that close, which needs
  market-on-close orders placed slightly earlier, so it is optimistic. 5 bp may be low for
  thinner names, and daily equal-weight rebalancing turnover isn't charged.
- **FinBERT** was trained on Financial PhraseBank sentences. Headlines are close but not the same.
  The planned LLM-scorer comparison fits into `scored_news` under a second model name.
- **Live track record.** It starts with the call for 2026-11-30 (made from the 2026-11-27 close).
  Nothing before it is backfilled.
- **NYT is wired in but not yet in these numbers.** The results above use FNSPID history only. Add
  the key, then re-run `backfill` and `train`.

## Setup

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-ml.txt

# Optional but recommended: second news source (free key)
#   https://developer.nytimes.com/my-apps -> New App -> enable "Archive API" -> copy the key
#   then add NYT_API_KEY=... to server/.env (see server/.env.example)

.venv/bin/python -m ml.fetch_fnspid            # ~1.1 GB of FNSPID ticker blocks into data/raw/ (one-time)
.venv/bin/python -m ml.pipeline backfill       # prices, FNSPID, NYT archive (about 13 s per month), live news, FinBERT, features
.venv/bin/python -m ml.pipeline train          # walk-forward + hold-out; writes ml/artifacts/
.venv/bin/python -m ml.pipeline daily          # fetch, clean, score, aggregate, check yesterday, predict
.venv/bin/python -m ml.pipeline status
.venv/bin/python -m pytest tests               # 45 tests
```

Everything is idempotent. Re-running a step only adds what is new, and FinBERT only scores
headlines that have no score yet. After adding the NYT key, run `backfill` then `train` again to
include NYT history in the evaluation.

**Schedule** (crontab, machine on US/Eastern). yfinance returns only the latest ~50 items per
ticker, so collect news a few times during the session. The daily job runs after the close.

```cron
0 10,13 * * 1-5  cd /path/to/InvesterMaster && .venv/bin/python -m ml.pipeline collect-news >> data/pipeline.log 2>&1
45 15   * * 1-5  cd /path/to/InvesterMaster && .venv/bin/python -m ml.pipeline collect-news >> data/pipeline.log 2>&1
45 16   * * 1-5  cd /path/to/InvesterMaster && .venv/bin/python -m ml.pipeline daily        >> data/pipeline.log 2>&1
```

On holidays the daily job finds no new session and does nothing. On early-close days, 4:45 PM is
still after the close.

**Site:** `python server/app.py`, then open `signals.html`. The API (`/api/signals/overview`,
`/api/signals/ticker/<T>`, `/api/signals/report`) opens the database read-only.

## Resume bullet

> Built an end-to-end, leakage-safe news-sentiment pipeline for 22 stocks (Python, FinBERT,
> scikit-learn, SQLite, Flask). It ingested 153K headlines (FNSPID history plus live Yahoo Finance,
> with a New York Times Archive API collector), enforced a 4 PM ET known-by rule with an NYSE calendar and append-only raw tables, and evaluated
> 5 models with purged walk-forward validation, a 6-month hold-out and a cost-aware backtest. It
> showed that sentiment added no significant lift (ΔAUC −0.010, 95% CI −0.040 to +0.019) and traced
> that to stale date-stamped news (ρ = 0.115 with prior-day returns vs 0.015 next-day). The daily
> job logs each prediction and grades it the next day on a live dashboard.
