"""SQLite storage for the sentiment pipeline (data/sentiment.db).

Raw tables (raw_news, raw_prices) and the prediction log are append-only: triggers reject
UPDATE and DELETE, so a bug further down the pipeline can never rewrite what was collected
or what was predicted. Everything else is derived and rebuilt from the raw tables.
"""
import sqlite3
from contextlib import contextmanager

from ml.config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_news (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    uid           TEXT NOT NULL UNIQUE,   -- sha1(origin|ticker|url-or-headline): makes re-ingest a no-op
    origin        TEXT NOT NULL,          -- fnspid_nasdaq | nyt | yfinance | newsapi
    ticker        TEXT NOT NULL,          -- ticker the source filed it under (NYT: company it is tagged with)
    headline      TEXT NOT NULL,
    summary       TEXT,
    source        TEXT,                   -- publisher / provider as given
    url           TEXT,
    published_raw TEXT NOT NULL,          -- timestamp exactly as the source gave it
    fetched_at    TEXT NOT NULL,          -- UTC, when we ingested it
    tags          TEXT                    -- source metadata as JSON (NYT: organizations, type, section)
);
CREATE INDEX IF NOT EXISTS idx_raw_news_ticker ON raw_news(ticker);

CREATE TABLE IF NOT EXISTS raw_prices (
    ticker     TEXT NOT NULL,
    date       TEXT NOT NULL,             -- session date (YYYY-MM-DD)
    open       REAL, high REAL, low REAL, close REAL, adj_close REAL,
    volume     INTEGER,
    dividends  REAL,
    splits     REAL,
    fetched_at TEXT NOT NULL,             -- yfinance prices are split-adjusted as of this time
    PRIMARY KEY (ticker, date)
);

CREATE TABLE IF NOT EXISTS clean_news (
    raw_id         INTEGER NOT NULL,      -- raw_news.id
    ticker         TEXT NOT NULL,         -- company the headline is about (may differ from the source tag)
    origin         TEXT NOT NULL,
    source_ticker  TEXT NOT NULL,         -- ticker the source filed it under
    headline       TEXT NOT NULL,
    source         TEXT,
    published_utc  TEXT,
    published_et   TEXT,
    time_precision TEXT,                  -- exact | date
    trading_day    TEXT,                  -- session whose close-time features may use this headline
    kept           INTEGER NOT NULL,
    drop_reason    TEXT,                  -- NULL when kept
    duplicate_of   INTEGER,               -- raw_id of the earliest copy, for dropped duplicates
    PRIMARY KEY (raw_id, ticker)
);
CREATE INDEX IF NOT EXISTS idx_clean_news_day ON clean_news(ticker, trading_day);

CREATE TABLE IF NOT EXISTS scored_news (
    raw_id    INTEGER NOT NULL,
    model     TEXT NOT NULL,              -- e.g. ProsusAI/finbert; room for an LLM scorer later
    p_pos     REAL, p_neg REAL, p_neu REAL,
    score     REAL NOT NULL,              -- p_pos - p_neg, in [-1, 1]
    label     TEXT NOT NULL,              -- argmax class
    scored_at TEXT NOT NULL,
    PRIMARY KEY (raw_id, model)
);

CREATE TABLE IF NOT EXISTS daily_sentiment (
    ticker      TEXT NOT NULL,
    date        TEXT NOT NULL,
    sent_mean   REAL NOT NULL,
    sent_max    REAL NOT NULL,
    sent_min    REAL NOT NULL,
    n_headlines INTEGER NOT NULL,
    share_neg   REAL NOT NULL,
    has_news    INTEGER NOT NULL,
    PRIMARY KEY (ticker, date)
);

CREATE TABLE IF NOT EXISTS predictions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    as_of_date    TEXT NOT NULL,          -- session t: features use only what was known by its close
    target_date   TEXT NOT NULL,          -- session t+1: the close being predicted
    ticker        TEXT NOT NULL,
    model_version TEXT NOT NULL,
    feature_set   TEXT NOT NULL,
    p_up          REAL NOT NULL,
    pred_up       INTEGER NOT NULL,
    close_as_of   REAL,
    sent_mean     REAL,
    n_headlines   INTEGER,
    features_json TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    UNIQUE (as_of_date, ticker, model_version)
);

CREATE TABLE IF NOT EXISTS prediction_outcomes (
    prediction_id INTEGER PRIMARY KEY REFERENCES predictions(id),
    actual_ret    REAL NOT NULL,
    actual_up     INTEGER NOT NULL,
    correct       INTEGER NOT NULL,
    checked_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    command     TEXT NOT NULL,
    status      TEXT NOT NULL,
    detail      TEXT
);
"""

APPEND_ONLY = ('raw_news', 'raw_prices', 'predictions', 'prediction_outcomes')


def _guards():
    out = []
    for table in APPEND_ONLY:
        for action in ('UPDATE', 'DELETE'):
            out.append(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} BEFORE {action} ON {table} "
                f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END;")
    return '\n'.join(out)


def connect(path=None):
    conn = sqlite3.connect(str(path or DB_PATH))
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA foreign_keys=ON')
    return conn


def init_db(path=None):
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.executescript(_guards())
        conn.commit()
    finally:
        conn.close()


@contextmanager
def session(path=None):
    init_db(path)
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()
