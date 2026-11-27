"""缺額通知的檢查邏輯（不連網：用假的 portal）。"""

import asyncio
import datetime as dt

import pytest

from hiking_mcp.parsers import CabinDay
from hiking_mcp.watch import WatchStore, check_all, describe

FUTURE = (dt.date.today() + dt.timedelta(days=20)).isoformat()
FUTURE2 = (dt.date.today() + dt.timedelta(days=21)).isoformat()
PAST = (dt.date.today() - dt.timedelta(days=1)).isoformat()


class FakePortal:
    """依 self.days 回傳月曆；記錄被查了幾次。"""

    def __init__(self):
        self.days: dict[str, tuple[int | None, int | None, int | None]] = {}  # date -> (beds, tents, queued)
        self.calls = 0

    async def cabin_calendar(self, park, cabin, year, month, fresh=False):
        self.calls += 1
        out = [
            CabinDay(date=d, status="有餘額", remaining_beds=b, remaining_tents=t, queued=q, reviewing=0, approved=0,
                     detail_url=f"https://hike.taiwan.gov.tw/x?sdate={d}")
            for d, (b, t, q) in self.days.items() if d[:7] == f"{year}-{month:02d}"
        ]
        return cabin, out

    async def forestry_cabin_calendar(self, cabin, year, month, fresh=False):
        self.calls += 1
        out = [{"date": d, "status": "有餘額", "facilities": [
            {"facility": "嘉明湖山屋床位", "remaining": b, "applied": 0},
            {"facility": "嘉明湖營地營地", "remaining": t, "applied": 0}]}
            for d, (b, t, _q) in self.days.items() if d[:7] == f"{year}-{month:02d}"]
        return "嘉明湖山屋/營地", out


@pytest.fixture
def store(tmp_path):
    return WatchStore(tmp_path / "w.json")


def run(coro):
    return asyncio.run(coro)


def test_add_validates_input(store):
    with pytest.raises(ValueError, match="park"):
        store.add("合歡山", "x", [FUTURE])
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        store.add("玉山", "排雲山莊", ["12/3"])
    with pytest.raises(ValueError, match="已經過了"):
        store.add("玉山", "排雲山莊", [PAST])
    with pytest.raises(ValueError, match="人數"):
        store.add("玉山", "排雲山莊", [FUTURE], need=0)
    w = store.add("林業署", "嘉明湖", [FUTURE, FUTURE], need=2, kind="beds")
    assert w.park == "林業署" and w.dates == [FUTURE]
    assert WatchStore(store.path).watches[0].id == w.id  # 有存檔


def test_notifies_once_then_rearms(store):
    portal = FakePortal()
    store.add("玉山", "排雲山莊", [FUTURE], need=2)
    portal.days[FUTURE] = (1, 0, 0)
    assert run(check_all(store, portal)) == []          # 不夠
    portal.days[FUTURE] = (5, 0, 0)
    ev = run(check_all(store, portal))
    assert len(ev) == 1 and ev[0].effective == 5        # 變夠了 → 通知
    assert run(check_all(store, portal)) == []          # 還是夠 → 不重複
    portal.days[FUTURE] = (0, 0, 0)
    run(check_all(store, portal))                       # 又被訂走
    portal.days[FUTURE] = (3, 0, 0)
    assert len(run(check_all(store, portal))) == 1      # 再空出來 → 再通知


def test_waitlist_is_subtracted(store):
    portal = FakePortal()
    store.add("玉山", "排雲山莊", [FUTURE], need=2)
    portal.days[FUTURE] = (136, 0, 221)  # 抽籤期：帳面餘額多，但排隊更多
    assert run(check_all(store, portal)) == []
    r = store.watches[0].last_result[FUTURE]
    assert r["remaining"] == 136 and r["effective"] == -85 and not r["ok"]


def test_kind_beds_tents_any(store):
    portal = FakePortal()
    portal.days[FUTURE] = (0, 4, 0)
    store.add("玉山", "圓峰山屋/營地", [FUTURE], need=3, kind="beds")
    store.add("玉山", "圓峰山屋/營地", [FUTURE], need=3, kind="tents")
    store.add("玉山", "圓峰山屋/營地", [FUTURE], need=3, kind="any")
    ev = run(check_all(store, portal))
    assert sorted(e.watch_id for e in ev) == sorted(w.id for w in store.watches[1:])


def test_same_month_queried_once_and_forestry(store):
    portal = FakePortal()
    portal.days[FUTURE] = (10, 2, None)
    portal.days[FUTURE2] = (0, 0, None)
    store.add("林業署", "嘉明湖", [FUTURE, FUTURE2], need=2)
    store.add("林業署", "嘉明湖", [FUTURE], need=1)
    ev = run(check_all(store, portal))
    assert len(ev) == 2
    months = {FUTURE[:7], FUTURE2[:7]}
    assert portal.calls == len(months)
    assert store.watches[0].cabin == "嘉明湖山屋/營地"  # 名稱換成官網的完整名稱


def test_unopened_date_and_expired_watch(store):
    portal = FakePortal()
    store.add("玉山", "排雲山莊", [FUTURE], need=1)
    run(check_all(store, portal))  # 官網還沒有這天
    assert store.watches[0].last_result[FUTURE]["effective"] is None
    store.watches[0].dates = [PAST]  # 模擬日期過了
    run(check_all(store, portal))
    assert store.watches == []


def test_describe_text():
    from hiking_mcp.watch import Event
    ev = Event(id="1", at="", watch_id="w", park="玉山", cabin="排雲山莊", date="2026-12-02",
               remaining=6, queued=3, effective=3, need=2, url="u")
    title, body = describe(ev)
    assert title == "排雲山莊 12/02 有空位"
    assert "剩 6 位，排隊 3 人，扣掉排隊還有 3 位（你要 2 位）" in body
