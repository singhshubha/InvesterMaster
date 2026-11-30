"""Paths, universe and constants for the sentiment pipeline."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / 'data'
DB_PATH = DATA_DIR / 'sentiment.db'
RAW_DIR = DATA_DIR / 'raw'
FNSPID_DIR = RAW_DIR / 'fnspid_nasdaq' / 'blocks'
ARTIFACTS_DIR = ROOT / 'ml' / 'artifacts'
REPORT_PATH = ARTIFACTS_DIR / 'report.json'

MARKET_TZ = 'America/New_York'
CALENDAR_START = '2005-01-01'
MARKET_TICKER = 'SPY'
FINBERT_MODEL = 'ProsusAI/finbert'

# Universe: ticker -> (company name, sector, name patterns).
# A headline is "about the company" if a name pattern or the ticker symbol matches (see
# ml/clean.py: symbols of 1-2 letters, or that are also words, only count as "(KR)",
# "NYSE: KR" or "$KR"). Patterns are case-insensitive regexes run on text whose curly quotes
# are straightened; (?-i:...) marks names that are also ordinary words ("Target", "Best Buy").
UNIVERSE = {
    # Retail (required by the plan)
    'WMT':   ('Walmart', 'Retail', [r'\bwal-?mart\b', r"\bsam's club\b"]),
    'TGT':   ('Target', 'Retail', [r"(?-i:(?<!Price )(?<!price )\bTarget(?:'s)?\b(?! [Pp]rice)(?! [Dd]ate))"]),
    'COST':  ('Costco', 'Retail', [r'\bcostco\b']),
    'KR':    ('Kroger', 'Retail', [r'\bkroger\b']),
    'ACI':   ('Albertsons', 'Retail', [r'\balbertsons\b', r'\bsafeway\b']),
    'HD':    ('Home Depot', 'Retail', [r'\bhome depot\b']),
    'LOW':   ("Lowe's", 'Retail', [r"\blowe'?s\b"]),
    'DG':    ('Dollar General', 'Retail', [r'\bdollar general\b']),
    'DLTR':  ('Dollar Tree', 'Retail', [r'\bdollar tree\b', r'\bfamily dollar\b']),
    'BBY':   ('Best Buy', 'Retail', [r'(?-i:\bBest Buy\b(?!-and)(?! [Nn]ow)(?! [Rr]ight)(?! [Ss]tocks?)(?! [Tt]oday))']),
    # Technology
    'AAPL':  ('Apple', 'Technology', [r'\bapple\b', r'\biphone\b']),
    'MSFT':  ('Microsoft', 'Technology', [r'\bmicrosoft\b']),
    'AMZN':  ('Amazon', 'Technology', [r'\bamazon\b', r'\baws\b']),
    'GOOGL': ('Alphabet', 'Technology', [r'\balphabet\b', r'\bgoogle\b', r'\byoutube\b']),
    'META':  ('Meta Platforms', 'Technology', [r'\bmeta platforms\b', r'(?-i:\bMeta\b)', r'\bfacebook\b', r'\binstagram\b']),
    'NVDA':  ('Nvidia', 'Technology', [r'\bnvidia\b']),
    # Other sectors
    'JPM':   ('JPMorgan Chase', 'Financials', [r'\bjpmorgan\b', r'\bjp morgan\b']),
    'BAC':   ('Bank of America', 'Financials', [r'\bbank of america\b', r'\bbofa\b']),
    'XOM':   ('Exxon Mobil', 'Energy', [r'\bexxon\b']),
    'CVX':   ('Chevron', 'Energy', [r'\bchevron\b']),
    'JNJ':   ('Johnson & Johnson', 'Health Care', [r'\bjohnson ?(?:&|and) ?johnson\b', r'\bj&j\b']),
    'PFE':   ('Pfizer', 'Health Care', [r'\bpfizer\b']),
    'UNH':   ('UnitedHealth', 'Health Care', [r'\bunitedhealth\b']),
    'KO':    ('Coca-Cola', 'Consumer Staples', [r'\bcoca-?cola\b', r'\bcoke\b']),
    'PEP':   ('PepsiCo', 'Consumer Staples', [r'\bpepsi(?:co)?\b', r'\bfrito-lay\b']),
    'PG':    ('Procter & Gamble', 'Consumer Staples', [r'\bprocter\b', r'\bp&g\b']),
    'MCD':   ("McDonald's", 'Consumer Discretionary', [r"\bmcdonald'?s\b"]),
    'SBUX':  ('Starbucks', 'Consumer Discretionary', [r'\bstarbucks\b']),
    'NKE':   ('Nike', 'Consumer Discretionary', [r'\bnike\b']),
    'DIS':   ('Disney', 'Consumer Discretionary', [r'\bdisney\b']),
    'TJX':   ('TJX Companies', 'Retail', [r'\btj ?maxx\b', r'\bmarshalls\b', r'\bhomegoods\b']),
    'ROST':  ('Ross Stores', 'Retail', [r'\bross stores\b']),
    'TSLA':  ('Tesla', 'Consumer Discretionary', [r'\btesla\b']),
    'GS':    ('Goldman Sachs', 'Financials', [r'\bgoldman\b']),
    'MS':    ('Morgan Stanley', 'Financials', [r'\bmorgan stanley\b']),
    'WFC':   ('Wells Fargo', 'Financials', [r'\bwells fargo\b']),
}

# Other symbols a ticker trades or traded under (FNSPID files Alphabet news under GOOG).
SYMBOL_ALIASES = {'GOOGL': ['GOOG'], 'META': ['FB']}
# Symbols that are also English words: never matched bare, only as "(LOW)", "NYSE: LOW", "$LOW".
WORD_SYMBOLS = {'LOW', 'COST', 'DIS', 'META', 'KO', 'PG', 'HD', 'DG', 'KR'}

# Tickers the model is trained and served on (22). The five retail names are required by the
# plan; the rest are the companies with the most 2022-2023 sessions with news in FNSPID after
# cleaning (see ml/README.md). The other UNIVERSE entries are only used to read headlines.
TICKERS = [
    'WMT', 'TGT', 'COST', 'KR', 'ACI', 'DLTR', 'TJX',          # retail
    'AAPL', 'MSFT', 'AMZN', 'GOOGL', 'META', 'NVDA', 'TSLA',   # mega-cap tech / growth
    'XOM', 'CVX', 'GS', 'WFC',                                  # energy, financials
    'DIS', 'SBUX', 'NKE', 'KO',                                 # consumer
]

# Historical news window. The news source (FNSPID, Nasdaq.com articles) is dense for large caps
# only from 2022, so history starts there; the last months are a hold-out never used for tuning.
HISTORY_START = '2022-01-01'
HISTORY_END = '2023-12-29'
HOLDOUT_START = '2023-07-01'

# Price history starts earlier so 20-day windows are warm on HISTORY_START.
PRICE_START = '2021-06-01'

# Label variants: plain direction, and direction ignoring moves smaller than 0.2%.
MIN_MOVE = 0.002

TRANSACTION_COST_BPS = 5.0   # one-way, per unit of position change
RANDOM_SEED = 42
