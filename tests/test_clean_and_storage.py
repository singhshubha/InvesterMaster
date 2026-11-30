"""News filters, NYT parsing, dedup, append-only raw tables and the backtest."""
import json
import sqlite3

import numpy as np
import pandas as pd
import pytest

from ml import clean, db, ingest
from ml.modeling import backtest


@pytest.mark.parametrize('headline, expected', [
    ('Analyst Raises Price Target on Walmart', ['WMT']),
    ("Target's profit halves on rising costs, warns of bigger margin hit", ['TGT']),
    ('Kroger (KR) Raises Dividend for the 17th Consecutive Year', ['KR']),
    ('Kroger To Acquire Albertsons Companies', ['KR', 'ACI']),
    ('PG&E files for bankruptcy protection', []),
    ('The slowest holiday season in years', []),
    ('3 Best Buy-and-Hold Stocks for 2023', []),
    ('Best Buy beats quarterly profit estimates', ['BBY']),
    ('Costco (COST) Q3 sales top estimates', ['COST']),
    ('Why Lowe’s stock is falling today', ['LOW']),
])
def test_relevance(headline, expected):
    assert set(clean.about(headline)) == set(expected)


@pytest.mark.parametrize('headline, expected', [
    ('Notable Thursday Option Activity: ACI, TTD, PLD', 'junk'),
    ('Consumer Sector Update for 06/20/2023: BOF, WMT, LUCY', 'junk'),
    ('Target (TGT) Dips More Than Broader Markets: What You Should Know', 'junk'),
    ('Walmart (WMT) Ex-Dividend Date Scheduled for March 17, 2023', 'junk'),
    ('3 Reasons to Buy Target Stock Right Now', 'clickbait'),
    ('Should You Buy Costco Before Earnings?', 'clickbait'),
    ('Better Buy: Walmart vs. Costco', 'clickbait'),
    ('Target profit halves on rising costs, warns of bigger margin hit', None),
    ('Kroger raises annual sales forecast on steady grocery demand', None),
])
def test_junk_and_clickbait(headline, expected):
    assert clean.filter_reason(headline) == expected


def nyt_doc(headline, abstract, orgs, kind='News', when='2023-05-18T14:05:00+0000', url=None):
    return {'headline': {'main': headline}, 'abstract': abstract, 'pub_date': when, 'source': 'The New York Times',
            'web_url': url or f'https://www.nytimes.com/{abs(hash(headline))}.html', 'type_of_material': kind,
            'section_name': 'Business', '_id': f'nyt://article/{abs(hash(headline))}',
            'keywords': [{'name': 'organizations', 'value': o, 'rank': i + 1} for i, o in enumerate(orgs)]}


def test_nyt_rows_use_headline_or_tagged_abstract():
    docs = [
        nyt_doc('Kroger and Albertsons Agree to Merge', 'A $25 billion deal.', ['Kroger Company']),
        nyt_doc('The Grocery Megamerger, Explained', 'Kroger wants to buy Albertsons.',
                ['Kroger Company', 'Albertsons Companies Inc']),
        nyt_doc('Holiday Shopping Starts Early', 'Walmart and Target cut prices.', ['Target Corporation']),
        nyt_doc('A Recipe for Soup', 'Nothing about companies.', []),
    ]
    rows = ingest.nyt_rows(docs, '2023-05-19T00:00:00Z')
    pairs = sorted((r[3], r[2]) for r in rows)
    assert pairs == sorted([
        ('Kroger and Albertsons Agree to Merge', 'KR'), ('Kroger and Albertsons Agree to Merge', 'ACI'),
        ('The Grocery Megamerger, Explained', 'KR'), ('The Grocery Megamerger, Explained', 'ACI'),
        ('Holiday Shopping Starts Early', 'TGT'),  # Walmart is named but not tagged by NYT -> not kept
    ])
    assert json.loads(rows[0][9])['organizations'] == ['Kroger Company']


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / 'test.db'
    db.init_db(path)
    c = db.connect(path)
    yield c
    c.close()


def test_raw_tables_are_append_only(conn):
    ingest._insert_news(conn, [('u1', 'yfinance', 'WMT', 'Walmart beats estimates on grocery sales', None, 'Reuters',
                                'https://x/1', '2023-05-18T14:00:00Z', '2023-05-18T15:00:00Z')])
    conn.commit()
    with pytest.raises(sqlite3.DatabaseError, match='append-only'):
        conn.execute("UPDATE raw_news SET headline = 'edited'")
    with pytest.raises(sqlite3.DatabaseError, match='append-only'):
        conn.execute('DELETE FROM raw_news')
    # Re-ingesting the same story is a no-op, not a duplicate.
    n = ingest._insert_news(conn, [('u1', 'yfinance', 'WMT', 'Walmart beats estimates on grocery sales', None,
                                    'Reuters', 'https://x/1', '2023-05-18T14:00:00Z', '2023-05-19T15:00:00Z')])
    assert n == 0


def test_clean_dedupes_syndicated_copies_and_maps_days(conn):
    rows = [
        ('a', 'yfinance', 'WMT', 'Walmart raises full-year forecast as shoppers trade down', None, 'Reuters',
         'https://r/1', '2023-05-18T14:00:00Z', 'x'),                      # 10:00 ET -> May 18
        ('b', 'yfinance', 'WMT', 'Walmart raises full-year forecast as shoppers trade down - Yahoo Finance', None,
         'Yahoo', 'https://y/1', '2023-05-18T16:30:00Z', 'x'),             # same story, later copy
        ('c', 'yfinance', 'WMT', 'Walmart raises its full-year forecast as shoppers trade down', None, 'AP',
         'https://ap/1', '2023-05-19T01:00:00Z', 'x'),                     # near-identical wording
        ('d', 'yfinance', 'WMT', 'Walmart to close underperforming stores in Chicago', None, 'CNBC',
         'https://c/1', '2023-05-18T21:00:00Z', 'x'),                      # 5 PM ET -> next session
    ]
    ingest._insert_news(conn, rows)
    conn.commit()
    out = clean.build_clean_news(conn).set_index('headline')
    kept = out[out['kept'] == 1]
    assert list(kept.index) == ['Walmart raises full-year forecast as shoppers trade down',
                                'Walmart to close underperforming stores in Chicago']
    assert kept['trading_day'].tolist() == ['2023-05-18', '2023-05-19']
    assert (out['drop_reason'] == 'duplicate').sum() == 2


def test_backtest_always_long_equals_buy_and_hold():
    days = pd.bdate_range('2023-01-02', periods=30)
    rng = np.random.default_rng(0)
    test = pd.DataFrame({'date': np.repeat(days, 3), 'ticker': ['A', 'B', 'C'] * 30,
                         'ret_next': rng.normal(0, 0.01, 90)})
    strat, hold, turnover, exposure = backtest(test, np.ones(90))
    np.testing.assert_allclose(strat.values, hold.values)
    assert exposure.eq(1).all() and turnover.iloc[1:].eq(0).all()
