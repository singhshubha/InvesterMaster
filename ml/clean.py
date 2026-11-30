"""Phase 3: clean and filter news. Rebuilds clean_news from raw_news (deterministic, idempotent).

For every raw headline:
  1. timestamps -> UTC and US/Eastern. FNSPID only carries a calendar date (its time fields
     are midnight placeholders, and the dataset's UTC conversion is known to be unreliable), so
     those rows get precision 'date'; live sources give exact times.
  2. trading_day via the 4 PM rule (ml/market_calendar.py).
  3. relevance: the headline must name the company (name pattern or ticker symbol). A headline
     is assigned to every universe company it names, whichever ticker the source filed it under.
  4. junk (templated option/ETF-flow/price-recap/ex-dividend/screen articles) and clickbait
     (listicles, "should you buy", "better buy", ...) are dropped.
  5. syndicated duplicates: same normalised headline for the same company within 3 days, or a
     near-identical one (word Jaccard >= 0.8) within 2 days; the earliest copy is kept.
Dropped rows stay in the table with kept = 0 and a drop_reason, so the filter can be audited.
"""
import json
import re
from urllib.parse import urlparse

import numpy as np
import pandas as pd

from ml import market_calendar as mc
from ml.config import MARKET_TZ, SYMBOL_ALIASES, UNIVERSE, WORD_SYMBOLS

QUOTES = str.maketrans({'’': "'", '‘': "'", '“': '"', '”': '"',
                        '–': '-', '—': '-', ' ': ' '})

JUNK = [
    # options / flows / screens / templated data pages
    r'\boption activity\b', r'\bput and call options\b', r'\bstock options? for\b', r'\byieldboost\b',
    r'\boptions? (?:begin|began) trading\b', r'\binteresting \w+ (?:stock )?options\b',
    r'\bguru fundamental report\b', r'\bquantitative stock analysis\b', r'\bvalidea\b',
    r'\betf (?:inflow|outflow) alert\b', r'\bnotable etf (?:inflow|outflow)\b', r'\bunusual options\b',
    r'\boptions now available\b', r'\b(?:unusual )?(?:call|put) option trade\b', r'\bfundamental analysis\b',
    r'\btop stock reports for\b', r'\bpart of zacks\b', r'\bzacks\b.*\bhighlights?\b', r'\bfeature highlights\b',
    r'\b13f filers?\b', r'\bzacks analyst blog\b', r'\bzacks (?:rank|industry outlook)\b',
    r'\bex-dividend\b', r'\bdaily dividend report\b', r'\bdividend channel\b', r'\bbnk invest\b',
    r'\bsector update for\b', r'^buzz-', r'^us stocks-', r'^global markets-', r'^stock market news for\b',
    r'\b(?:pre-?market|pre market|after-?hours|after hours|midday|mid-day) (?:most active|movers)\b',
    r'\bstocks moving in\b', r'\bbiggest movers\b', r'\bstocks that hit 52-week\b',
    r'\bearnings scheduled for\b', r'\bshort interest\b', r'\bcrosses (?:above|below)\b',
    r'\boversold\b', r'\boverbought\b', r'\brsi\b', r'\bmoving average\b', r'\bimplied volatility\b',
    # Zacks-style daily price recaps (describe today's move, which the price features already have)
    r'(?:market|markets)\s*(?:gains|dips|falls|rises|takes a dip|ascends|declines)?\s*:\s*'
    r"(?:what you should know|key facts|some facts to note|here's why|what to know|facts to note)",
    r'\b(?:fell|rose|dips|rises|declines|gains|moves|outpaces|lags|trails) (?:more|less) than (?:the )?broader market',
    r'\b(?:outpaces|lags|trails|beats|underperforms|outperforms) (?:the )?(?:broader )?(?:stock )?market\b',
    r'\b(?:as|while) (?:the )?(?:broader )?(?:stock )?market (?:gains|falls|dips|rises|takes a dip|ascends|declines)\b',
]

CLICKBAIT = [
    r'^\d+\s+(?:[\w\'&-]+\s+){0,5}(?:stocks?|reasons?|things|charts|ways|signs|companies|picks|etfs|aristocrats|kings)\b',
    r'^(?:got|have) \$', r'\binvest \$\d', r'\$\d[\d,]* (?:in|into) \w+ stock\b',
    r'\bshould you (?:buy|sell)\b', r'\bis it (?:a|time to) (?:buy|sell)\b', r'\bbetter buy\b',
    r'\bis \S.{0,40}? (?:stock )?a (?:buy|sell|smart buy|good buy|bargain)\b',
    r'\b(?:to )?buy (?:right )?now\b', r'\bbuy today\b', r'\bstocks? to (?:buy|watch|own|hold)\b',
    r'\bwhere will .+ be in \d+ years?\b', r'\bmillionaire', r'\bhold forever\b', r'\bno-brainer\b',
    r'\bmonster\b', r'\bprediction:', r'^forget\b', r'\bcould make you\b', r'\bretire (?:rich|early)\b',
    r'\bpassive income\b', r"\bdon't miss\b", r"\byou (?:won't|wouldn't) believe\b",
    r'\b(?:over|under)valued\?', r"\bhere's why you should\b", r"\bhere's why (?:investors|i)\b",
    r'\bbrokers suggest investing\b', r'\bread this before\b', r'\bstrong buy\b', r'\btop-ranked\b',
    r'\bbull of the day\b', r'\bbear of the day\b', r'\bsmart money\b', r'\bwarren buffett\b',
    r'\bwall street analysts think\b', r'\bis a good investment\b', r'\btime to buy\b', r'\bbuy the (?:\d+% )?dip\b',
    r'\breasons to (?:buy|bite|add|own|hold|sell|love)\b', r'\bbetter (?:\w+ )?stock:', r'^best (?:\w+ )?stock to buy\b',
    r'\bgenerational wealth\b', r'\bhand over fist\b', r'\bbillionaires? (?:are|is) buying\b',
]

# NYT "type_of_material" values that are not company news.
NYT_NON_NEWS = {'letter', 'correction', 'obituary (obit)', 'obituary', 'paid death notice', 'quote',
                'list', 'interactive feature', 'video', 'slideshow', 'recipe'}

JUNK_RE = re.compile('|'.join(JUNK), re.I)
CLICKBAIT_RE = re.compile('|'.join(CLICKBAIT), re.I)
SOURCE_SUFFIX_RE = re.compile(r'\s+[-|]\s+[^-|]{2,40}$')
TOKEN_RE = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")


def ticker_symbol_regex(ticker):
    syms = [ticker] + SYMBOL_ALIASES.get(ticker, [])
    alt = '|'.join(map(re.escape, syms))
    parts = [rf'\((?:(?:NYSE|NASDAQ|Nasdaq|NasdaqGS|NYSEArca)\s*:\s*)?(?:{alt})\)',
             rf'\b(?:NYSE|NASDAQ|Nasdaq)\s*:\s*(?:{alt})\b',
             rf'\$(?:{alt})\b']
    bare = [s for s in syms if len(s) >= 3 and s not in WORD_SYMBOLS]
    if bare:
        parts.append(rf'\b(?:{"|".join(bare)})\b')
    return '(?-i:' + '|'.join(parts) + ')'


MATCHERS = {t: re.compile('|'.join(pats + [ticker_symbol_regex(t)]), re.I)
            for t, (_, _, pats) in UNIVERSE.items()}


def normalise(text):
    return (text or '').translate(QUOTES).strip()


def dedupe_key(headline):
    h = SOURCE_SUFFIX_RE.sub('', normalise(headline)).lower()
    return ' '.join(TOKEN_RE.findall(h))


def about(headline):
    text = normalise(headline)
    return [t for t, rx in MATCHERS.items() if rx.search(text)]


def _tags(tags):
    try:
        return json.loads(tags) if tags else {}
    except (TypeError, ValueError):
        return {}


def about_row(origin, headline, summary=None, tags=None):
    """Companies a headline is about. NYT also counts a company that its editors tagged as an
    organization *and* that the abstract names (NYT headlines often don't name the company)."""
    names = about(headline)
    if origin == 'nyt':
        orgs = set(about(' ; '.join(_tags(tags).get('organizations', []))))
        names += [t for t in about(summary or '') if t in orgs and t not in names]
    return names


def filter_reason(headline, tags=None):
    text = normalise(headline)
    if (_tags(tags).get('type') or '').lower() in NYT_NON_NEWS:
        return 'junk'
    if len(text) < 15 or len(text.split()) < 4:
        return 'junk'
    if JUNK_RE.search(text):
        return 'junk'
    if CLICKBAIT_RE.search(text):
        return 'clickbait'
    return None


def parse_times(raw):
    """UTC timestamps + precision. FNSPID: the stated date at midnight ET, precision 'date'."""
    is_date_only = raw['origin'].eq('fnspid_nasdaq')
    out = pd.Series(pd.NaT, index=raw.index, dtype='datetime64[ns, UTC]')
    if is_date_only.any():
        d = pd.to_datetime(raw.loc[is_date_only, 'published_raw'].str[:10], errors='coerce')
        out.loc[is_date_only] = d.dt.tz_localize(MARKET_TZ).dt.tz_convert('UTC')
    if (~is_date_only).any():
        out.loc[~is_date_only] = pd.to_datetime(raw.loc[~is_date_only, 'published_raw'], utc=True,
                                                errors='coerce', format='mixed')
    precision = np.where(is_date_only, 'date', 'exact')
    return out, precision


def _mark_duplicates(df):
    """df: kept rows for one ticker sorted by time. Returns duplicate_of (raw_id or NaN)."""
    dup_of = pd.Series(np.nan, index=df.index)
    times = df['published_utc'].dt.tz_convert(None).to_numpy()
    keys = df['key'].values
    ids = df['raw_id'].values
    tokens = [set(k.split()) for k in keys]
    anchor_by_key = {}
    recent = []  # (time, idx) of kept rows, for near-duplicate checks
    window_exact = np.timedelta64(3, 'D')
    window_near = np.timedelta64(2, 'D')
    for i in range(len(df)):
        t, k = times[i], keys[i]
        a = anchor_by_key.get(k)
        if a is not None and t - times[a] <= window_exact:
            dup_of.iloc[i] = ids[a]
            continue
        recent = [j for j in recent if t - times[j] <= window_near]
        near = None
        if len(tokens[i]) >= 4:
            for j in recent:
                inter = len(tokens[i] & tokens[j])
                if inter and inter / len(tokens[i] | tokens[j]) >= 0.8:
                    near = j
                    break
        if near is not None:
            dup_of.iloc[i] = ids[near]
            continue
        anchor_by_key[k] = i
        recent.append(i)
    return dup_of


def build_clean_news(conn):
    raw = pd.read_sql('SELECT id AS raw_id, origin, ticker AS source_ticker, headline, summary, source, url, '
                      'published_raw, tags FROM raw_news', conn)
    if raw.empty:
        return pd.DataFrame()
    raw['published_utc'], raw['time_precision'] = parse_times(raw)
    raw['trading_day'] = mc.assign_trading_day(raw['published_utc'], raw['time_precision']).values
    raw['source'] = raw['source'].where(raw['source'].notna() & (raw['source'] != ''),
                                        raw['url'].map(lambda u: urlparse(u).netloc.replace('www.', '') if u else None))
    raw['reason'] = [filter_reason(h, t) for h, t in zip(raw['headline'], raw['tags'])]
    raw['about'] = [about_row(o, h, s, t) for o, h, s, t in zip(raw['origin'], raw['headline'], raw['summary'], raw['tags'])]
    raw['key'] = raw['headline'].map(dedupe_key)

    # One row per (headline, company): every company it names, plus the source tag if it names none.
    raw['candidates'] = [list(dict.fromkeys(a + [s])) if s not in a and not a else a
                         for a, s in zip(raw['about'], raw['source_ticker'])]
    df = raw.explode('candidates').rename(columns={'candidates': 'ticker'})
    df = df[df['ticker'].isin(UNIVERSE)].reset_index(drop=True)
    named = [t in a for t, a in zip(df['ticker'], df['about'])]
    df['drop_reason'] = np.where(df['trading_day'].isna(), 'no_timestamp',
                         np.where(df['reason'].notna(), df['reason'],
                         np.where(~np.array(named, dtype=bool), 'not_about_company', None)))
    df['duplicate_of'] = np.nan

    kept = df['drop_reason'].isna()
    for ticker, idx in df[kept].groupby('ticker').groups.items():
        part = df.loc[idx].sort_values(['published_utc', 'raw_id'])
        dups = _mark_duplicates(part)
        df.loc[dups.index, 'duplicate_of'] = dups
    df.loc[df['duplicate_of'].notna(), 'drop_reason'] = 'duplicate'
    df['kept'] = df['drop_reason'].isna().astype(int)

    out = pd.DataFrame({
        'raw_id': df['raw_id'].astype(int),
        'ticker': df['ticker'],
        'origin': df['origin'],
        'source_ticker': df['source_ticker'],
        'headline': df['headline'],
        'source': df['source'],
        'published_utc': df['published_utc'].dt.strftime('%Y-%m-%dT%H:%M:%SZ'),
        'published_et': df['published_utc'].dt.tz_convert(MARKET_TZ).dt.strftime('%Y-%m-%dT%H:%M:%S%z'),
        'time_precision': df['time_precision'],
        'trading_day': pd.to_datetime(df['trading_day']).dt.strftime('%Y-%m-%d'),
        'kept': df['kept'],
        'drop_reason': df['drop_reason'],
        'duplicate_of': df['duplicate_of'].astype('Int64'),
    })
    conn.execute('DELETE FROM clean_news')
    conn.executemany(
        'INSERT INTO clean_news (raw_id, ticker, origin, source_ticker, headline, source, published_utc, published_et, '
        'time_precision, trading_day, kept, drop_reason, duplicate_of) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        [tuple(None if (isinstance(v, float) and np.isnan(v)) or v is pd.NA else v for v in row)
         for row in out.itertuples(index=False, name=None)])
    conn.commit()
    return out
