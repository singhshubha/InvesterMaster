"""The 4 PM rule: a headline may only feed the features of a session whose close is after it."""
import pandas as pd
import pytest

from ml.market_calendar import assign_trading_day, latest_completed_session, next_session


def et(s):
    return pd.Timestamp(s, tz='America/New_York').tz_convert('UTC')


@pytest.mark.parametrize('published, precision, expected', [
    ('2023-07-06 09:30:00', 'exact', '2023-07-06'),   # morning of a trading day -> same day
    ('2023-07-06 15:59:59', 'exact', '2023-07-06'),   # one second before the close
    ('2023-07-06 16:00:00', 'exact', '2023-07-07'),   # at the close is NOT before it -> next day
    ('2023-07-06 18:30:00', 'exact', '2023-07-07'),   # after the close
    ('2023-07-08 11:00:00', 'exact', '2023-07-10'),   # Saturday -> Monday
    ('2023-07-07 20:00:00', 'exact', '2023-07-10'),   # Friday evening -> Monday
    ('2023-07-04 10:00:00', 'exact', '2023-07-05'),   # Independence Day (closed) -> next session
    ('2023-07-03 12:59:00', 'exact', '2023-07-03'),   # early-close day (1 PM): before the real close
    ('2023-07-03 13:30:00', 'exact', '2023-07-05'),   # after the 1 PM close, July 4 closed
    ('2023-11-24 14:00:00', 'exact', '2023-11-27'),   # day after Thanksgiving, closed at 1 PM
    ('2023-07-06 00:00:00', 'date', '2023-07-07'),    # date only: can't prove it beat the close
    ('2023-07-07 00:00:00', 'date', '2023-07-10'),    # date-only Friday -> Monday
    ('2023-07-03 00:00:00', 'date', '2023-07-05'),    # date-only before a holiday
])
def test_assign_trading_day(published, precision, expected):
    out = assign_trading_day(pd.Series([et(published)]), [precision])
    assert out.iloc[0] == pd.Timestamp(expected)


def test_vectorised_mixed_precision():
    s = pd.Series([et('2023-07-06 10:00'), et('2023-07-06 00:00')])
    out = assign_trading_day(s, ['exact', 'date'])
    assert list(out.dt.strftime('%Y-%m-%d')) == ['2023-07-06', '2023-07-07']


def test_next_session_and_completed_session():
    assert next_session('2023-07-03') == pd.Timestamp('2023-07-05')
    assert next_session('2023-12-29') == pd.Timestamp('2024-01-02')
    # 4:10 PM on a normal day: the close is only 10 minutes old, so the previous session is the
    # latest one with final prices.
    assert latest_completed_session(et('2023-07-06 16:10')) == pd.Timestamp('2023-07-05')
    assert latest_completed_session(et('2023-07-06 16:45')) == pd.Timestamp('2023-07-06')
