"""各單位山屋／入園的申請期間與抽籤時程（2026-11 查證各單位申辦須知，規定可能變動）。

- 玉山：入園日前 2 個月～前 5 天；需抽籤的路線與宿營地在入園日前 1 個月公開抽籤（遇假日順延），之後依申請先後排隊遞補。
- 雪霸：入園日前 2 個月～前 5 天，每日 07:00–23:00；不抽籤，每晚 23:00 依序排床位，入園前 5 日仍無床位自動退件。
- 太魯閣：入園日前 2 個月～前 5 天 15:00（畢祿、羊頭單攻到前 3 天）；不抽籤，依送件時間先後排序，每條路線 10 隊候補。
- 林業署嘉明湖、向陽、天池：住宿日前 60 日～前 5 日；前 30 日 15:00 抽籤，之後每日 15:00 候補抽籤。
- 林業署檜谷：行程前 30 日抽籤，約 15:30 公布（須知未寫申請期間）。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass

from .timeutil import today_tw

HIKE = "https://hike.taiwan.gov.tw/"


@dataclass(frozen=True)
class Rule:
    summary: str
    open_months: int | None = None   # 前 N 個月開放
    open_days: int | None = None     # 或前 N 天開放
    close_days: int | None = None    # 前 N 天截止
    close_time: str = ""
    lottery_months: int | None = None
    lottery_days: int | None = None
    lottery_time: str = ""
    allocation: str = ""             # 抽籤 / 先後順序
    after: str = ""                  # 抽籤或額滿後怎麼遞補
    source: str = ""
    caveat: str = ""


RULES: dict[str, Rule] = {
    "玉山": Rule(
        summary="入園前 2 個月～前 5 天申請；排雲等需抽籤的山屋在前 1 個月抽籤，之後排隊遞補。",
        open_months=2, close_days=5, lottery_months=1, lottery_time="15:00",
        allocation="需抽籤的路線與宿營地抽籤；其餘依申請先後審查",
        after="抽籤後依申請時間先後排隊遞補",
        source=HIKE + "news_7_1.aspx?ID=1147",
        caveat="抽籤日遇例假日、國定假日順延；其他路線須於入園前 10 天提出。",
    ),
    "雪霸": Rule(
        summary="入園前 2 個月～前 5 天，每天 07:00–23:00 申請；不抽籤，每晚 23:00 依序排床位。",
        open_months=2, close_days=5, close_time="23:00",
        allocation="不抽籤，每晚 23:00 依申請順序排定床位",
        after="床位不足時候補；入園前 5 天仍排不到會自動退件",
        source=HIKE + "notice_a7.aspx",
        caveat="開放時間為每天 07:00；非傳統路線須於入園前 10 個工作日申請。",
    ),
    "太魯閣": Rule(
        summary="入園前 2 個月～前 5 天 15:00 申請；不抽籤，依送件先後排序。",
        open_months=2, close_days=5, close_time="15:00",
        allocation="不抽籤，依申請送件時間先後排序",
        after="承載量額滿時每條路線有 10 隊候補；床位依申請先後遞補",
        source="https://hike.taiwan.gov.tw/NationPark/manasystem/news/files/news/403069e9-9fe9-4a6a-a497-1dc4ca1ae600.pdf",
        caveat="畢祿山、羊頭山單攻可申請到前 3 天；連續假期須在放假前 1 天 15:00 前完成。",
    ),
    "林業署": Rule(
        summary="入住前 60 天～前 5 天申請；前 30 天 15:00 抽籤，之後每天 15:00 抽空位。",
        open_days=60, close_days=5, lottery_days=30, lottery_time="15:00",
        allocation="前 30 天 15:00 抽籤",
        after="未中籤列入候補，之後每天 15:00 針對空出的床位或營位抽籤",
        source=HIKE + "notice_b3.aspx",
        caveat="外籍人士可在入住前 120～61 天提前申請。",
    ),
}

CABIN_RULES: dict[str, Rule] = {
    "檜谷山莊/營地": Rule(
        summary="行程前 30 天抽籤（約 15:30 公布），之後由候補重新抽籤；申請期間以官網為準。",
        lottery_days=30, lottery_time="15:30",
        allocation="前 30 天抽籤",
        after="中籤後 5 日內未繳款，由系統從候補重新抽籤",
        source=HIKE + "notice_b1.aspx",
        caveat="須知未寫開放申請的起始日；另需申請入山證。",
    ),
}


def rule_for(park: str, cabin: str = "") -> Rule | None:
    return CABIN_RULES.get(cabin) or RULES.get(park)


def months_before(d: dt.date, n: int) -> dt.date:
    """往前 n 個月的同一天；那個月沒有這一天時，取下個月 1 號（依雪霸說明：4/29 沒有 2/29 時算 3/1）。"""
    y, m = d.year, d.month - n
    while m < 1:
        m += 12
        y -= 1
    try:
        return dt.date(y, m, d.day)
    except ValueError:
        y2, m2 = (y + 1, 1) if m == 12 else (y, m + 1)
        return dt.date(y2, m2, 1)


def key_dates(park: str, cabin: str, date: str | dt.date) -> dict:
    """某個入住／入園日的關鍵日期：開放申請、抽籤、截止。"""
    d = dt.date.fromisoformat(date) if isinstance(date, str) else date
    r = rule_for(park, cabin)
    if r is None:
        return {}
    out: dict = {"date": d.isoformat(), "rule": asdict(r)}
    if r.open_months:
        out["opens"] = months_before(d, r.open_months).isoformat()
    elif r.open_days:
        out["opens"] = (d - dt.timedelta(days=r.open_days)).isoformat()
    if r.lottery_months:
        out["lottery"] = months_before(d, r.lottery_months).isoformat()
    elif r.lottery_days:
        out["lottery"] = (d - dt.timedelta(days=r.lottery_days)).isoformat()
    if r.close_days:
        out["closes"] = (d - dt.timedelta(days=r.close_days)).isoformat()
    today = today_tw().isoformat()
    if "opens" in out and today < out["opens"]:
        out["phase"] = "尚未開放申請"
    elif "closes" in out and today > out["closes"]:
        out["phase"] = "已截止申請"
    elif "lottery" in out and today <= out["lottery"]:
        out["phase"] = "可申請，等待抽籤"
    elif "lottery" in out:
        out["phase"] = "已抽籤，現在是候補／遞補階段"
    else:
        out["phase"] = "可申請"
    return out
