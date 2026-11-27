"""網頁後端月曆快取（stale-while-revalidate）的單元測試，不連網。"""

import asyncio
import json

import pytest

from hiking_mcp import web
from hiking_mcp.portal import PortalError


@pytest.fixture
def fake_fetch(monkeypatch):
    calls = []

    async def fetch(park, cabin, year, month):
        calls.append((park, cabin, year, month))
        await asyncio.sleep(0.01)
        if cabin == "壞掉":
            raise PortalError("官網錯誤")
        return {"park": park, "cabin": cabin, "month": f"{year}-{month:02d}", "queried_at": "x", "days": [len(calls)]}

    monkeypatch.setattr(web, "_fetch_calendar", fetch)
    return calls


def test_fresh_hit_does_not_refetch(fake_fetch):
    async def run():
        store = web.CalendarStore(None)
        a, stale_a = await store.get("玉山", "排雲山莊", 2026, 12)
        b, stale_b = await store.get("玉山", "排雲山莊", 2026, 12)
        return a, b, stale_a, stale_b

    a, b, sa, sb = asyncio.run(run())
    assert a is b and not sa and not sb
    assert len(fake_fetch) == 1


def test_stale_entry_returned_immediately_and_refreshed(fake_fetch):
    async def run():
        store = web.CalendarStore(None)
        first, _ = await store.get("玉山", "排雲山莊", 2026, 12)
        first["at"] -= web.CalendarStore.FRESH + 1  # 讓它過期
        old, stale = await store.get("玉山", "排雲山莊", 2026, 12)
        await asyncio.sleep(0.05)  # 等背景更新
        new, stale2 = await store.get("玉山", "排雲山莊", 2026, 12)
        return first, old, stale, new, stale2

    first, old, stale, new, stale2 = asyncio.run(run())
    assert stale and old is first
    assert not stale2 and new["payload"]["days"] == [2]
    assert len(fake_fetch) == 2


def test_concurrent_requests_share_one_fetch(fake_fetch):
    async def run():
        store = web.CalendarStore(None)
        return await asyncio.gather(*[store.get("雪霸", "七卡山莊", 2026, 12) for _ in range(5)])

    results = asyncio.run(run())
    assert len(fake_fetch) == 1
    assert all(r[0] is results[0][0] for r in results)


def test_errors_are_cached_briefly(fake_fetch):
    async def run():
        store = web.CalendarStore(None)
        e1, _ = await store.get("太魯閣", "壞掉", 2026, 12)
        e2, _ = await store.get("太魯閣", "壞掉", 2026, 12)
        return e1, e2

    e1, e2 = asyncio.run(run())
    assert e1["error"] == "官網錯誤" and e1 is e2
    assert len(fake_fetch) == 1


def test_cache_persists_to_disk(fake_fetch, tmp_path):
    path = tmp_path / "cache.json"

    async def run():
        store = web.CalendarStore(path)
        await store.get("林業署", "嘉明湖山屋/營地", 2026, 12)
        await store._save_task

    asyncio.run(run())
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert "林業署|嘉明湖山屋/營地|2026-12" in saved

    reloaded = web.CalendarStore(path)

    async def again():
        return await reloaded.get("林業署", "嘉明湖山屋/營地", 2026, 12)

    entry, stale = asyncio.run(again())
    assert not stale and len(fake_fetch) == 1  # 從硬碟讀到，不再查詢
