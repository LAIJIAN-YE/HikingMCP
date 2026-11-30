"""背景預先抓取：快到期的資料在背景重抓，使用者不用等上游。"""

import asyncio
import datetime as dt

import httpx
import pytest

from hiking_mcp import portal, weather, web


def test_ttl_cache_margin_only_affects_prefetch_task():
    c = portal._TTLCache()
    c.set("k", "old", ttl=200)
    assert c.get("k") == "old"
    token = portal._refresh_margin.set(300)  # 預抓：還剩 200 秒 < 300，視為過期
    try:
        assert c.get("k") is None
    finally:
        portal._refresh_margin.reset(token)
    assert c.get("k") == "old"  # 使用者的請求照樣拿到

    async def both():
        async def prefetch():
            portal._refresh_margin.set(300)
            await asyncio.sleep(0)
            return c.get("k")

        async def user():
            await asyncio.sleep(0)
            return c.get("k")

        return await asyncio.gather(asyncio.create_task(prefetch()), asyncio.create_task(user()))

    assert asyncio.run(both()) == [None, "old"]


def test_portal_warm_refetches_only_expiring(monkeypatch):
    hp = portal.HikePortal(client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    calls = []

    async def routes():
        if hp._cache.get("routes") is None:
            calls.append("routes")
            hp._cache.set("routes", ["r"], ttl=15 * 60)
        return ["r"]

    async def names():
        if hp._cache.get("names") is None:
            calls.append("names")
            hp._cache.set("names", {}, ttl=60 * 60)
        return {}

    async def baiyue():
        return []

    monkeypatch.setattr(hp, "routes", routes)
    monkeypatch.setattr(hp, "all_cabin_names", names)
    monkeypatch.setattr(hp, "baiyue", baiyue)
    asyncio.run(hp.warm(360))
    assert calls == ["routes", "names"]
    asyncio.run(hp.warm(360))
    assert calls == ["routes", "names"]  # 都還很新：不重抓
    hp._cache._data["routes"] = (hp._cache._data["routes"][0] - 10 * 60, ["r"])  # 只剩 5 分鐘
    asyncio.run(hp.warm(360))
    assert calls == ["routes", "names", "routes"]
    assert portal._refresh_margin.get() == 0.0


@pytest.fixture
def wcache(monkeypatch):
    monkeypatch.setattr(weather, "_cache", weather._Cache())
    monkeypatch.setattr(weather, "_cwa_key", lambda: "")
    monkeypatch.setattr(weather, "today_tw", lambda: dt.date(2026, 12, 1))
    calls = []

    async def fetch(regs):
        calls.append(1)
        return [{} for _ in regs]

    monkeypatch.setattr(weather, "_fetch", fetch)
    return calls


def test_weather_refresh_before_expiry(wcache):
    asyncio.run(weather.outlook())
    asyncio.run(weather.outlook(refresh_before=360))
    assert len(wcache) == 1  # 剛抓的，不重抓
    weather._cache.fc_at -= weather.TTL - 300  # 還剩 5 分鐘到期
    asyncio.run(weather.outlook())
    assert len(wcache) == 1  # 使用者的請求：還沒到期，直接回
    asyncio.run(weather.outlook(refresh_before=360))
    assert len(wcache) == 2  # 預抓：先重抓


def test_weather_users_dont_wait_while_refreshing(wcache, monkeypatch):
    first = asyncio.run(weather.outlook())
    gate = asyncio.Event

    async def scenario():
        started, release = gate(), gate()

        async def slow(regs):
            started.set()
            await release.wait()
            return [{} for _ in regs]

        monkeypatch.setattr(weather, "_fetch", slow)
        weather._cache.fc_at -= weather.TTL  # 過期
        bg = asyncio.create_task(weather.outlook(refresh_before=360))
        await started.wait()
        got = await asyncio.wait_for(weather.outlook(), timeout=1)  # 正在重抓：不用等
        release.set()
        new = await bg
        return got, new

    got, new = asyncio.run(scenario())
    assert got is first and new is not first


def test_prefetch_once_swallows_errors_and_skips_portal_at_night(monkeypatch):
    seen = []

    async def bad_weather(refresh_before=0):
        seen.append(("weather", refresh_before))
        raise weather.UpstreamDown("HTTP 429")

    async def warm(within):
        seen.append(("portal", within))

    monkeypatch.setattr(web.weather, "outlook", bad_weather)
    monkeypatch.setattr(web._shared, "warm", warm)
    monkeypatch.setattr(web, "now_tw", lambda: dt.datetime(2026, 12, 1, 10))
    asyncio.run(web._prefetch_once())
    assert seen == [("weather", web.PREFETCH_MARGIN), ("portal", web.PREFETCH_MARGIN)]
    seen.clear()
    monkeypatch.setattr(web, "now_tw", lambda: dt.datetime(2026, 12, 1, 3))
    asyncio.run(web._prefetch_once())
    assert seen == [("weather", web.PREFETCH_MARGIN)]
