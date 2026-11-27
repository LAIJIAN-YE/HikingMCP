"""台灣時間：主機時區是 UTC（例如 Render）時，仍要用 UTC+8。"""

import datetime as dt
import os
import time

import pytest

from hiking_mcp import timeutil


def test_taipei_offset_is_plus_eight():
    now = timeutil.now_tw()
    assert now.utcoffset() == dt.timedelta(hours=8)
    utc_now = dt.datetime.now(dt.timezone.utc)
    assert abs((now - utc_now).total_seconds()) < 5  # 同一個瞬間，只是時區不同
    assert timeutil.today_tw() == now.date()
    assert len(timeutil.stamp()) == 16


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="Windows 沒有 time.tzset")
def test_ignores_host_timezone(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        expected = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
        assert timeutil.stamp() == expected
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_stamp_matches_utc_plus_8_even_on_windows():
    expected = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
    got = timeutil.stamp()
    # 跨分鐘時允許差 1 分鐘
    assert got == expected or abs(
        (dt.datetime.strptime(got, "%Y-%m-%d %H:%M") - dt.datetime.strptime(expected, "%Y-%m-%d %H:%M")).total_seconds()
    ) <= 60
