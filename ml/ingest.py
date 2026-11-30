"""Phase 2: collect raw data. Every function here only INSERTs (raw tables are append-only).

- prices:   yfinance daily bars (unadjusted close + dividends + splits) for the universe and SPY
- history:  FNSPID Nasdaq.com headlines from the blocks saved by ml/fetch_fnspid.py
- NYT:      New York Times Archive API (history and live, exact timestamps; needs NYT_API_KEY)
- live:     yfinance news (no key needed); NewsAPI too when NEWSAPI_KEY is set
"""
import hashlib
import json
import os
import time
from datetime import datetime, timezone

import pandas as pd
import requests
import yfinance as yf

from ml import market_calendar as mc
from ml.config import FNSPID_DIR, MARKET_TICKER, PRICE_START, SYMBOL_ALIASES, TICKERS, UNIVERSE

SUMMARY_CHARS = 600


def _now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _uid(origin, ticker, url, headline):
    key = f'{origin}|{ticker}|{url or headline}'
    return hashlib.sha1(key.encode('utf-8')).hexdigest()


def _insert_news(conn, rows):
    """rows: (uid, origin, ticker, headline, summary, source, url, published_raw, fetched_at[, tags])."""
    before = conn.total_changes
    conn.executemany(
        'INSERT OR IGNORE INTO raw_news (uid, origin, ticker, headline, summary, source, url, published_raw, fetched_at, tags) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', [tuple(r) + (None,) * (10 - len(r)) for r in rows])
    return conn.total_changes - before


# ---------------------------------------------------------------------------
# Prices
# ---------------------------------------------------------------------------

def collect_prices(conn, tickers=None, start=None, now_utc=None):
    """Insert completed daily bars only: a session is stored once its close is 30+ minutes old,
    so an intraday partial bar can never be frozen into the append-only table."""
    tickers = list(tickers or TICKERS) + [MARKET_TICKER]
    last_done = mc.latest_completed_session(now_utc)
    fetched_at = _now()
    total = 0
    for ticker in dict.fromkeys(tickers):
        row = conn.execute('SELECT MAX(date) FROM raw_prices WHERE ticker = ?', (ticker,)).fetchone()
        begin = start or (row[0] if row and row[0] else PRICE_START)
        if row and row[0] and row[0] >= last_done.strftime('%Y-%m-%d'):
            continue
        hist = yf.Ticker(ticker).history(start=begin, end=(last_done + pd.Timedelta(days=1)).strftime('%Y-%m-%d'),
                                         auto_adjust=False, actions=True)
        if hist.empty:
            continue
        hist = hist[hist['Close'].notna()]
        dates = hist.index.tz_localize(None).normalize() if hist.index.tz is not None else hist.index.normalize()
        rows = [
            (ticker, d.strftime('%Y-%m-%d'), r['Open'], r['High'], r['Low'], r['Close'], r['Adj Close'],
             int(r['Volume']) if pd.notna(r['Volume']) else None,
             float(r.get('Dividends', 0) or 0), float(r.get('Stock Splits', 0) or 0), fetched_at)
            for d, (_, r) in zip(dates, hist.iterrows()) if d <= last_done
        ]
        before = conn.total_changes
        conn.executemany(
            'INSERT OR IGNORE INTO raw_prices (ticker, date, open, high, low, close, adj_close, volume, dividends, splits, fetched_at) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', rows)
        total += conn.total_changes - before
    conn.commit()
    return total


# ---------------------------------------------------------------------------
# Historical news: FNSPID (Nasdaq.com) blocks
# ---------------------------------------------------------------------------

def import_fnspid(conn):
    """Load every downloaded block. Blocks of companies outside the universe are kept too: their
    headlines often name universe companies, and ml/clean.py assigns news by what it names."""
    alias_to_ticker = {a: t for t, aliases in SYMBOL_ALIASES.items() for a in aliases}
    fetched_at = _now()
    total = 0
    for path in sorted(FNSPID_DIR.glob('*.csv')):
        symbol = path.stem
        ticker = alias_to_ticker.get(symbol, symbol)
        df = pd.read_csv(path, usecols=['Date', 'Article_title', 'Stock_symbol', 'Url', 'Publisher', 'Lsa_summary'],
                         dtype=str, keep_default_na=False)
        df = df[(df['Stock_symbol'] == symbol) & (df['Article_title'].str.strip() != '')]
        rows = [
            (_uid('fnspid_nasdaq', ticker, r.Url, r.Article_title), 'fnspid_nasdaq', ticker,
             r.Article_title.strip(), (r.Lsa_summary or '')[:SUMMARY_CHARS] or None,
             r.Publisher or None, r.Url or None, r.Date, fetched_at)
            for r in df.itertuples(index=False)
        ]
        total += _insert_news(conn, rows)
    conn.commit()
    return total


# ---------------------------------------------------------------------------
# Live news
# ---------------------------------------------------------------------------

def collect_yfinance_news(conn, tickers=None, count=50):
    fetched_at = _now()
    total = 0
    for ticker in tickers or TICKERS:
        try:
            items = yf.Ticker(ticker).get_news(count=count) or []
        except Exception as e:  # network or schema hiccup: skip this ticker, keep the run going
            print(f'yfinance news {ticker}: {e}')
            continue
        rows = []
        for item in items:
            c = item.get('content') or item
            title = (c.get('title') or '').strip()
            published = c.get('pubDate') or c.get('displayTime')
            if not title or not published:
                continue
            url = ((c.get('canonicalUrl') or {}).get('url') or (c.get('clickThroughUrl') or {}).get('url'))
            summary = (c.get('summary') or c.get('description') or '')[:SUMMARY_CHARS] or None
            source = (c.get('provider') or {}).get('displayName')
            rows.append((_uid('yfinance', ticker, url, title), 'yfinance', ticker, title, summary, source, url,
                         published, fetched_at))
        total += _insert_news(conn, rows)
    conn.commit()
    return total


NYT_ARCHIVE_URL = 'https://api.nytimes.com/svc/archive/v1/{year}/{month}.json'
NYT_MIN_INTERVAL = 13  # seconds between calls; NYT's free tier allows about 5 per minute


def nyt_rows(docs, fetched_at):
    """Turn NYT Archive API docs into raw_news rows, one per universe company the doc is about.
    Docs about none of them are not stored (they are outside the project's scope)."""
    from ml.clean import about_row  # local import: clean imports nothing from ingest
    rows = []
    for d in docs:
        headline = ((d.get('headline') or {}).get('main') or '').strip()
        published = d.get('pub_date')
        if not headline or not published:
            continue
        orgs = [k.get('value') for k in d.get('keywords') or []
                if str(k.get('name', '')).lower().startswith('organization') and k.get('value')]
        tags = json.dumps({'organizations': orgs, 'type': d.get('type_of_material'),
                           'section': d.get('section_name'), 'id': d.get('_id') or d.get('uri')})
        summary = (d.get('abstract') or d.get('snippet') or '')[:SUMMARY_CHARS] or None
        url = d.get('web_url')
        for ticker in about_row('nyt', headline, summary, tags):
            rows.append((_uid('nyt', ticker, url, headline), 'nyt', ticker, headline, summary,
                         d.get('source') or 'The New York Times', url, published, fetched_at, tags))
    return rows


def collect_nyt_archive(conn, months):
    """months: iterable of (year, month). One Archive API call per month returns every NYT
    article of that month; re-fetching a month only adds articles not stored yet."""
    key = os.environ.get('NYT_API_KEY')
    if not key or key.startswith('your_'):
        print('NYT_API_KEY not set: skipping New York Times news')
        return 0
    fetched_at = _now()
    total = 0
    last_call = 0.0
    for year, month in months:
        for attempt in range(4):
            time.sleep(max(0.0, NYT_MIN_INTERVAL - (time.time() - last_call)))
            last_call = time.time()
            try:
                resp = requests.get(NYT_ARCHIVE_URL.format(year=year, month=month), params={'api-key': key}, timeout=180)
            except requests.RequestException as e:
                print(f'nyt {year}-{month:02d}: {e}')
                continue
            if resp.status_code == 429:  # rate limited: back off and retry
                time.sleep(60 * (attempt + 1))
                continue
            if resp.status_code in (401, 403):
                raise RuntimeError('NYT API rejected the key: check NYT_API_KEY and that the Archive API is enabled for the app')
            resp.raise_for_status()
            docs = (resp.json().get('response') or {}).get('docs') or []
            n = _insert_news(conn, nyt_rows(docs, fetched_at))
            conn.commit()
            total += n
            print(f'nyt {year}-{month:02d}: {len(docs)} articles, {n} new company rows', flush=True)
            break
    return total


def collect_newsapi_news(conn, tickers=None):
    key = os.environ.get('NEWSAPI_KEY')
    if not key or key.startswith('your_'):
        return 0
    fetched_at = _now()
    total = 0
    for ticker in tickers or TICKERS:
        name = UNIVERSE[ticker][0]
        try:
            resp = requests.get('https://newsapi.org/v2/everything', timeout=10, params={
                'q': f'"{name}"', 'searchIn': 'title', 'language': 'en', 'sortBy': 'publishedAt',
                'pageSize': 50, 'apiKey': key})
            resp.raise_for_status()
            articles = resp.json().get('articles', [])
        except requests.RequestException as e:
            print(f'newsapi {ticker}: {e}')
            continue
        rows = [
            (_uid('newsapi', ticker, a.get('url'), a.get('title')), 'newsapi', ticker, a['title'].strip(),
             (a.get('description') or '')[:SUMMARY_CHARS] or None, (a.get('source') or {}).get('name'),
             a.get('url'), a['publishedAt'], fetched_at)
            for a in articles if a.get('title') and a.get('publishedAt')
        ]
        total += _insert_news(conn, rows)
    conn.commit()
    return total
