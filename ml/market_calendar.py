"""NYSE trading calendar and the 4 PM rule.

The single rule behind every feature: it must be known by the close of session t.
A headline is assigned to the first session whose *close* is strictly after the headline's
timestamp. That gives exactly the plan's mapping:

    before 4:00 PM ET on a trading day       -> that day
    at/after 4:00 PM, weekends, holidays     -> the next trading day
    early-close days (1:00 PM)               -> the real close is used, not 4:00 PM

When a source only gives a date (no time of day) we cannot prove the headline was out before
the close, so it is treated as arriving at the end of that date, i.e. the next trading day.
"""
from functools import lru_cache

import exchange_calendars as xcals
import numpy as np
import pandas as pd

from ml.config import CALENDAR_START, MARKET_TZ


@lru_cache(maxsize=1)
def nyse():
    end = (pd.Timestamp.now(tz=MARKET_TZ) + pd.Timedelta(days=360)).strftime('%Y-%m-%d')
    return xcals.get_calendar('XNYS', start=CALENDAR_START, end=end)


@lru_cache(maxsize=1)
def _schedule():
    sched = nyse().schedule
    sessions = pd.DatetimeIndex(sched.index).tz_localize(None).normalize()
    closes = pd.DatetimeIndex(sched['close']).tz_convert('UTC')
    return sessions, closes


def sessions(start=None, end=None):
    idx, _ = _schedule()
    if start is not None:
        idx = idx[idx >= pd.Timestamp(start)]
    if end is not None:
        idx = idx[idx <= pd.Timestamp(end)]
    return idx


def session_close_utc(day):
    idx, closes = _schedule()
    pos = idx.get_loc(pd.Timestamp(day).normalize())
    return closes[pos]


def next_session(day):
    idx, _ = _schedule()
    pos = idx.searchsorted(pd.Timestamp(day).normalize(), side='right')
    return idx[pos] if pos < len(idx) else pd.NaT


def assign_trading_day(published_utc, precision):
    """Vectorised mapping of timestamps to the session that may use them.

    published_utc: tz-aware UTC timestamps. For precision == 'date' this must be midnight
    US/Eastern of the stated date, expressed in UTC.
    precision: 'exact' or 'date' per row.
    Returns a Series of tz-naive session dates (NaT if beyond the calendar).
    """
    # Compare in one resolution: pandas may parse to us or s while the calendar is in ns.
    ts = pd.DatetimeIndex(pd.to_datetime(published_utc, utc=True)).as_unit('ns')
    prec = np.asarray(precision)
    # A date-only stamp is pushed to the very end of its ET day before the lookup.
    effective = ts.where(prec != 'date', ts + pd.Timedelta(days=1) - pd.Timedelta(seconds=1))
    idx, closes = _schedule()
    missing = pd.isna(effective)
    pos = np.searchsorted(closes.as_unit('ns').asi8, effective.asi8, side='right')
    out = np.full(len(ts), np.datetime64('NaT', 'ns'))
    ok = (pos < len(idx)) & ~missing
    out[ok] = idx.as_unit('ns').values[pos[ok]]
    return pd.Series(out, index=getattr(published_utc, 'index', None))


def latest_completed_session(now_utc=None, buffer_minutes=30):
    """Most recent session whose close was at least `buffer_minutes` ago (final prices only)."""
    now = pd.Timestamp(now_utc) if now_utc is not None else pd.Timestamp.now(tz='UTC')
    if now.tzinfo is None:
        now = now.tz_localize('UTC')
    idx, closes = _schedule()
    done = closes <= now - pd.Timedelta(minutes=buffer_minutes)
    return idx[done][-1]
