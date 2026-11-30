"""Download only the ticker blocks we need from FNSPID's 23 GB Nasdaq news file.

FNSPID (Dong et al., 2024, CC BY-NC 4.0) ships `Stock_news/nasdaq_exteral_data.csv`, sorted by
Stock_symbol, so each ticker is one contiguous byte range. This script binary-searches byte
offsets with HTTP Range requests and saves just those ranges, byte-for-byte, to
data/raw/fnspid_nasdaq/blocks/<SYMBOL>.csv (CSV header prepended). Nothing is parsed or edited
here; ml/ingest.py reads the blocks into raw_news.

    python -m ml.fetch_fnspid            # all tickers in ml/config.py
    python -m ml.fetch_fnspid WMT COST   # specific tickers
"""
import json
import re
import sys
import time

import requests

from ml.config import FNSPID_DIR, SYMBOL_ALIASES, UNIVERSE

URL = 'https://huggingface.co/datasets/Zihan1004/FNSPID/resolve/main/Stock_news/nasdaq_exteral_data.csv'
HEADER = (b'Unnamed: 0,Date,Article_title,Stock_symbol,Url,Publisher,Author,Article,'
          b'Lsa_summary,Luhn_summary,Textrank_summary,Lexrank_summary\n')
# A record starts on a new line with "<row>.0,<date> UTC,<title>,<SYMBOL>,". Titles may be quoted.
RECORD = re.compile(rb'\n(\d+)\.0,(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC),("(?:[^"]|"")*"|[^,"\n]*),([A-Z][A-Z.\-]*),')

session = requests.Session()


def _get(start, end):
    for attempt in range(5):
        try:
            r = session.get(URL, headers={'Range': f'bytes={start}-{end}'}, timeout=60)
            if r.status_code == 206:
                return r.content
            if r.status_code == 416:
                return b''
            r.raise_for_status()
        except requests.RequestException:
            if attempt == 4:
                raise
        time.sleep(2 ** attempt)
    raise RuntimeError('range request failed')


def file_size():
    r = session.head(URL, allow_redirects=True, timeout=60)
    r.raise_for_status()
    return int(r.headers.get('x-linked-size') or r.headers['Content-Length'])


def probe(offset, window=1 << 18):
    """First record starting after `offset`: (byte_pos, row, symbol), or None past the tagged part."""
    while window <= 1 << 23:
        chunk = _get(max(offset - 1, 0), offset + window)
        m = RECORD.search(chunk)
        if m:
            return max(offset - 1, 0) + m.start() + 1, int(m.group(1)), m.group(4).decode()
        window <<= 2
    return None


def first_offset(pred, size, window=1 << 18):
    """Byte offset of the first record whose symbol satisfies the monotone predicate `pred`."""
    lo, hi, hi_pos = 0, size, size
    while hi - lo > window:
        mid = (lo + hi) // 2
        hit = probe(mid)
        if hit is not None and not pred(hit[2]):
            lo = hit[0]
        else:
            hi, hi_pos = mid, (hit[0] if hit else size)
    chunk = _get(max(lo - 1, 0), min(hi_pos + 1, size))
    base = max(lo - 1, 0)
    for m in RECORD.finditer(chunk):
        if pred(m.group(4).decode()):
            return base + m.start() + 1
    return hi_pos


def fetch_symbol(symbol, size):
    start = first_offset(lambda s: s >= symbol, size)
    end = first_offset(lambda s: s > symbol, size)
    out = FNSPID_DIR / f'{symbol}.csv'
    info = {'symbol': symbol, 'start': start, 'end': end, 'bytes': max(end - start, 0)}
    if end <= start:
        print(f'{symbol}: not in file', flush=True)
        return info
    with open(out, 'wb') as fh:
        fh.write(HEADER)
        pos = start
        while pos < end:
            nxt = min(pos + (64 << 20), end)
            fh.write(_get(pos, nxt - 1))
            pos = nxt
    print(f'{symbol}: {info["bytes"] / 1e6:.1f} MB -> {out}', flush=True)
    return info


def main(argv):
    tickers = argv or list(UNIVERSE)
    FNSPID_DIR.mkdir(parents=True, exist_ok=True)
    size = file_size()
    manifest_path = FNSPID_DIR / 'manifest.json'
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    for ticker in tickers:
        for symbol in [ticker] + SYMBOL_ALIASES.get(ticker, []):
            if symbol in manifest and (FNSPID_DIR / f'{symbol}.csv').exists():
                print(f'{symbol}: already downloaded', flush=True)
                continue
            manifest[symbol] = fetch_symbol(symbol, size) | {'url': URL, 'file_size': size}
            manifest_path.write_text(json.dumps(manifest, indent=2))


if __name__ == '__main__':
    main(sys.argv[1:])
