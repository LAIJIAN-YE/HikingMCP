"""登山天氣評分（不連網：用假的 Open-Meteo 回應）。"""

import asyncio
import datetime as dt

import httpx
import pytest
from starlette.testclient import TestClient

from hiking_mcp import server, weather, web

DAY0 = dt.date(2026, 12, 1)


def _hourly(start: dt.date, days: int, **over) -> dict:
    """從 start 前 3 天開始的逐時資料；over 可指定 {欄位: (日期, 小時範圍, 值)} 覆寫。"""
    t0 = dt.datetime.combine(start - dt.timedelta(days=3), dt.time(0))
    n = (days + 3) * 24
    times = [(t0 + dt.timedelta(hours=i)).strftime("%Y-%m-%dT%H:00") for i in range(n)]
    base = {
        "precipitation_probability": 0, "precipitation": 0.0, "wind_gusts_10m": 15.0,
        "apparent_temperature": 8.0, "cloud_cover": 10, "cape": 0.0,
    }
    h = {"time": times, **{k: [v] * n for k, v in base.items()}}
    for key, rules in over.items():
        for day, hours, val in rules:
            for hr in hours:
                i = times.index(f"{day.isoformat()}T{hr:02d}:00")
                h[key][i] = val
    return h


def test_clear_day_scores_good():
    r = weather.score_day(weather.DayInput(pop=[0] * 10, rain=[0] * 10, gust=[15] * 10, feel=[8] * 10, cloud=[10] * 10))
    assert r["score"] == 100 and r["level"] == "good" and r["reasons"] == [] and not r["veto"]


def test_rainy_afternoon_storm_lowers_score_with_reasons():
    d = weather.DayInput(pop=[80] * 10, rain=[1.0] * 10, gust=[20] * 10, feel=[10] * 10, cloud=[95] * 10, cape=[1500] * 4)
    r = weather.score_day(d)
    assert r["level"] == "poor" and r["score"] < 60
    assert any("降雨機率 80%" in x for x in r["reasons"])
    assert len(r["reasons"]) <= 3


@pytest.mark.parametrize("field,value,text", [
    ("rain72", 250.0, "累積雨量"),
    ("gust", [75.0], "陣風"),
    ("rain", [25.0], "雨量"),
])
def test_vetoes(field, value, text):
    d = weather.DayInput(pop=[0], rain=[0], gust=[10], feel=[10], cloud=[0])
    setattr(d, field, value)
    r = weather.score_day(d)
    assert r["veto"] and r["level"] == "poor" and r["score"] == 0
    assert text in r["reasons"][0]


def test_cold_penalty_mentions_feels_like():
    r = weather.score_day(weather.DayInput(pop=[0], rain=[0], gust=[10], feel=[-10, -2], cloud=[0]))
    assert r["score"] == 90 and "體感低溫 -10°C" in r["reasons"]


def test_days_from_hourly_walk_window_and_rain72():
    h = _hourly(DAY0, 3,
                precipitation=[(DAY0 - dt.timedelta(days=1), range(0, 10), 5.0),  # 前一天 50 mm
                               (DAY0, range(15, 20), 9.0)],                         # 14 點後的雨不算
                cape=[(DAY0, range(5, 11), 3000.0)])                              # 上午的 CAPE 不算
    out = weather.days_from_hourly(h, DAY0, days=5)
    assert [d.isoformat() for d, _ in out] == ["2026-12-01", "2026-12-02", "2026-12-03"]  # 超出預報範圍就停
    d0 = out[0][1]
    assert len(d0.pop) == 10 and sum(d0.rain) == 0 and d0.cape == [0.0] * 4
    assert d0.rain72 == 50.0
    assert out[1][1].rain72 == 95.0  # 第二天的 72 小時涵蓋前一天的 50 mm 與當天下午的 45 mm


def test_days_from_hourly_tolerates_nulls_and_bad_columns():
    h = _hourly(DAY0, 1)
    h["wind_gusts_10m"] = [None] * len(h["time"])
    h["cloud_cover"] = [1, 2]  # 長度不符就整欄忽略
    (_, d), = weather.days_from_hourly(h, DAY0, days=1)
    assert d.gust == [] and d.cloud == [] and len(d.pop) == 10


def test_regions_merge_split_groups():
    regs = [r for r in weather.regions() if r["kind"] == "baiyue"]
    names = [r["name"] for r in regs]
    assert len(names) == len(set(names)) and len(regs) >= 15
    hehuan = next(r for r in regs if r["name"] == "合歡群峰")
    assert len(hehuan["peaks"]) >= 3
    yushan = next(r for r in regs if r["name"] == "玉山群峰")
    assert yushan["ele"] > 3800 and 23 < yushan["lat"] < 24 and 120 < yushan["lon"] < 122


def test_small_and_mid_regions():
    regs = weather.regions()
    small = [r for r in regs if r["kind"] == "small"]
    mid = [r for r in regs if r["kind"] == "mid"]
    assert len(small) >= 90 and len(mid) >= 30
    tun = next(r for r in small if r["name"] == "大屯山")
    assert tun["county"] == "臺北市" and tun["ele"] == 1092  # 「台北市、新北市」取第一個並改成「臺」
    assert all("台" not in r["county"] and r["county"] for r in small)
    for r in mid:
        assert r["band"] <= r["ele"] < r["band"] + 500  # 代表山在自己的海拔帶裡
        assert r["count"] >= len(r["peaks"]) and len(r["peaks"]) <= weather.MID_PEAKS_SHOWN
        assert r["name"].startswith(r["county"])
    assert sum(r["count"] for r in mid) >= 1000
    assert len({(r["county"], r["band"]) for r in mid}) == len(mid)


def _fake_outlook(monkeypatch, rainy_region="玉山群峰"):
    regs = weather.regions()
    fcs = []
    for r in regs:
        over = {}
        if r["name"] == rainy_region:
            over = {"precipitation_probability": [(DAY0, range(5, 15), 90)], "precipitation": [(DAY0, range(5, 15), 3.0)]}
        fcs.append({"hourly": _hourly(DAY0, 7, **over)})
    return regs, fcs


def test_build_outlook_and_pick(monkeypatch):
    regs, fcs = _fake_outlook(monkeypatch)
    data = weather.build_outlook(regs, fcs, DAY0)
    assert data["source"].startswith("天氣預報：Open-Meteo") and len(data["regions"]) == len(regs)
    assert all(len(r["days"]) == 7 for r in data["regions"])
    ranking = weather.pick(data, date="2026-12-01")["ranking"]
    assert ranking[-1]["region"] == "玉山群峰" and ranking[-1]["veto"]  # 30 mm → 排除
    assert ranking[0]["score"] == 100
    only = weather.pick(data, query="玉山", kind="baiyue")["regions"]
    assert [r["region"] for r in only] == ["玉山群峰"] and len(only[0]["best"]) == 3
    assert "2026-12-01" not in [d["date"] for d in only[0]["best"]]
    by_peak = weather.pick(data, query="南湖大山")["regions"]
    assert all("南湖大山" in r["peaks"] for r in by_peak)
    taipei = weather.pick(data, date="2026-12-01", kind="small", county="台北")["ranking"]
    assert taipei and all(r["kind"] == "small" for r in taipei)
    assert {"大屯山", "七星山"} <= {r["region"] for r in taipei}
    mid_hl = weather.pick(data, kind="mid", county="花蓮縣")["regions"]
    assert mid_hl and all(r["region"].startswith("花蓮縣") for r in mid_hl)
    assert weather.pick(data)["total"] == len(regs)  # 太多時只給摘要


@pytest.fixture
def fresh_cache(monkeypatch):
    monkeypatch.setattr(weather, "_cache", weather._Cache())
    monkeypatch.setattr(weather, "today_tw", lambda: DAY0)


def test_outlook_caches_and_serves_stale_on_error(monkeypatch, fresh_cache):
    regs, fcs = _fake_outlook(monkeypatch)
    calls = []

    async def ok(_regs):
        calls.append(1)
        return fcs

    monkeypatch.setattr(weather, "_fetch", ok)
    a = asyncio.run(weather.outlook())
    b = asyncio.run(weather.outlook())
    assert a is b and len(calls) == 1

    async def boom(_regs):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(weather, "_fetch", boom)
    weather._cache.at -= weather.TTL + 1  # 過期，但還在可用舊資料的時間內
    assert asyncio.run(weather.outlook()) is a
    weather._cache.at -= weather.STALE_MAX
    with pytest.raises(httpx.ConnectError):
        asyncio.run(weather.outlook())


def test_api_weather_ok_and_503(monkeypatch, fresh_cache):
    regs, fcs = _fake_outlook(monkeypatch)

    async def ok(_regs):
        return fcs

    monkeypatch.setattr(weather, "_fetch", ok)
    c = TestClient(web.app)
    r = c.get("/api/weather")
    assert r.status_code == 200 and "max-age=1800" in r.headers["cache-control"]
    body = r.json()
    assert body["regions"][0]["days"][0]["date"] == "2026-12-01"
    assert {x["kind"] for x in body["regions"]} == {"baiyue", "small", "mid"}
    assert all("reasons" not in d and "codes" in d for x in body["regions"] for d in x["days"])
    assert all(len(x["peaks"]) <= 4 and 21 < x["lat"] < 27 and 118 < x["lon"] < 123 for x in body["regions"])
    assert all("band" in x and "count" in x for x in body["regions"] if x["kind"] == "mid")

    async def boom(_regs):
        raise ValueError("天氣資料格式不符")

    monkeypatch.setattr(weather, "_cache", weather._Cache())
    monkeypatch.setattr(weather, "_fetch", boom)
    r = c.get("/api/weather")
    assert r.status_code == 503 and "格式" not in r.text


def test_mcp_tool(monkeypatch, fresh_cache):
    regs, fcs = _fake_outlook(monkeypatch)

    async def ok(_regs):
        return fcs

    monkeypatch.setattr(weather, "_fetch", ok)
    r = asyncio.run(server.get_hiking_weather(date="2026-12-01"))
    assert r["ranking"][-1]["region"] == "玉山群峰" and "中央氣象署" in r["note"]
    assert "error" in asyncio.run(server.get_hiking_weather(date="12/01"))
    assert "error" in asyncio.run(server.get_hiking_weather(kind="hill"))
    r = asyncio.run(server.get_hiking_weather(date="2026-12-01", kind="mid", county="南投"))
    assert r["ranking"] and all(x["kind"] == "mid" for x in r["ranking"])
