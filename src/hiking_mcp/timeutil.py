"""台灣時間（UTC+8，沒有日光節約時間）。

伺服器部署在雲端時預設是 UTC，資料時間與「今天在哪個申請階段」都要以台灣時間計算，
所以不依賴主機的時區設定，一律用這裡的函式。
"""

from __future__ import annotations

import datetime as dt

TAIPEI = dt.timezone(dt.timedelta(hours=8), "Asia/Taipei")


def now_tw() -> dt.datetime:
    return dt.datetime.now(TAIPEI)


def today_tw() -> dt.date:
    return now_tw().date()


def stamp() -> str:
    """顯示用的「資料時間」，例如 2026-11-27 13:27。"""
    return now_tw().strftime("%Y-%m-%d %H:%M")
