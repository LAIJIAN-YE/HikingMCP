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
    monkeypatch.setattr(weather, "_cwa_key", lambda: "")  # 預設不連中央氣象署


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

    tries = []

    async def boom(_regs):
        tries.append(1)
        raise httpx.ConnectError("down")

    monkeypatch.setattr(weather, "_fetch", boom)
    weather._cache.fc_at -= weather.TTL + 1  # 過期，但還在可用舊資料的時間內
    c = asyncio.run(weather.outlook())
    assert c["regions"] == a["regions"] and len(tries) == 1
    asyncio.run(weather.outlook())
    assert len(tries) == 1  # 失敗後 5 分鐘內不再打上游
    weather._cache.fc_retry = 0
    weather._cache.fc_at -= weather.STALE_MAX
    with pytest.raises(weather.UpstreamDown, match="ConnectError"):
        asyncio.run(weather.outlook())
    assert len(tries) == 2
    with pytest.raises(weather.UpstreamDown):  # 沒資料時 60 秒內直接回錯誤，不再打上游
        asyncio.run(weather.outlook())
    assert len(tries) == 2


def test_upstream_reason_includes_status(monkeypatch, fresh_cache):
    req = httpx.Request("GET", "https://api.open-meteo.com/v1/forecast?x=1")
    resp = httpx.Response(429, json={"error": True, "reason": "Daily API request limit exceeded."}, request=req)

    async def limited(_regs):
        raise httpx.HTTPStatusError("429", request=req, response=resp)

    monkeypatch.setattr(weather, "_fetch", limited)
    r = TestClient(web.app).get("/api/weather")
    assert r.status_code == 503 and r.headers["retry-after"] == "60"
    assert r.json()["reason"] == "HTTP 429：Daily API request limit exceeded."
    assert "open-meteo" not in r.text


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

    monkeypatch.setattr(weather, "_cache", weather._Cache())  # 這個 ValueError 會變成 UpstreamDown("ValueError")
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


# ------------------------------------------------------------ 中央氣象署警特報

def _warn_payload(*items):
    """items：(縣市, 現象, 開始, 結束)"""
    locs = {}
    for c, phen, a, b in items:
        locs.setdefault(c, []).append({"info": {"language": "zh-TW", "phenomena": phen, "significance": "特報"},
                                       "validTime": {"startTime": a, "endTime": b}})
    return {"success": "true", "records": {"location": [
        {"locationName": c, "geocode": 1.0, "hazardConditions": {"hazards": hz}} for c, hz in locs.items()
    ] + [{"locationName": "雲林縣", "hazardConditions": {"hazards": []}}]}}


def test_parse_warnings_and_window_overlap():
    w = weather.parse_warnings(_warn_payload(
        ("新北市", "陸上強風", "2026-12-01 00:00:00", "2026-12-01 23:00:00"),
        ("台東縣", "豪雨", "2026-12-01 15:00:00", "2026-12-02 06:00:00"),   # 「台」改成「臺」
        ("花蓮縣", "低溫", "壞掉的時間", "2026-12-02 06:00:00"),             # 時間格式錯就略過
    ))
    assert set(w) == {"新北市", "臺東縣"}
    d1, d2 = dt.date(2026, 12, 1), dt.date(2026, 12, 2)
    assert weather.active_alerts(w, ["臺北市", "新北市"], d1) == ["陸上強風"]
    assert weather.active_alerts(w, ["臺東縣"], d1) == []          # 15:00 開始，行走時段已結束
    assert weather.active_alerts(w, ["臺東縣"], d2) == ["豪雨"]    # 隔天 06:00 前仍有效
    assert weather.active_alerts(w, ["雲林縣"], d1) == []
    assert weather.parse_warnings({}) == {} and weather.parse_warnings(None) == {}


def test_warning_veto_and_penalty():
    base = dict(pop=[0], rain=[0], gust=[10], feel=[10], cloud=[0])
    heavy = weather.score_day(weather.DayInput(**base), ["大雨"])
    assert heavy["veto"] and heavy["codes"][0] == "v_warn" and "大雨特報" in heavy["reasons"][0]
    assert weather.score_day(weather.DayInput(**base), ["颱風"])["veto"]
    wind = weather.score_day(weather.DayInput(**base), ["陸上強風"])
    assert not wind["veto"] and wind["score"] == 100 - weather.WARN_PENALTY
    assert wind["codes"][0] == "warn" and wind["summary"]["warn"] == ["陸上強風"]
    assert "warn" not in weather.score_day(weather.DayInput(**base))["summary"]


def test_every_region_has_counties():
    regs = weather.regions()
    assert all(r["counties"] for r in regs)
    yushan = next(r for r in regs if r["name"] == "玉山群峰")
    assert {"南投縣", "嘉義縣"} & set(yushan["counties"])
    tun = next(r for r in regs if r["name"] == "大屯山")
    assert tun["counties"] == ["臺北市", "新北市"]


def test_outlook_applies_warnings_and_handles_failure(monkeypatch, fresh_cache):
    regs, fcs = _fake_outlook(monkeypatch)

    async def ok(_regs):
        return fcs

    calls = []

    async def warns(key):
        calls.append(key)
        return weather.parse_warnings(_warn_payload(("南投縣", "豪雨", "2026-12-01 00:00:00", "2026-12-01 23:00:00")))

    monkeypatch.setattr(weather, "_fetch", ok)
    monkeypatch.setattr(weather, "_fetch_warnings", warns)
    monkeypatch.setattr(weather, "_cwa_key", lambda: "TEST-KEY")
    data = asyncio.run(weather.outlook())
    assert data["warnings_checked"] and data["warnings_enabled"] and calls == ["TEST-KEY"]
    mid_nt = [r for r in data["regions"] if r["kind"] == "mid" and r["county"] == "南投縣"]
    assert mid_nt and all(r["days"][0]["veto"] and r["days"][0]["codes"][0] == "v_warn" for r in mid_nt)
    assert all(not r["days"][1]["veto"] for r in mid_nt)  # 隔天沒有特報
    yushan = next(r for r in data["regions"] if r["name"] == "玉山群峰")
    assert yushan["days"][0]["veto"]                      # 百岳山區跨到南投縣
    # 30 分鐘內不重抓；過期後抓失敗：沿用舊的特報、5 分鐘內不再試
    asyncio.run(weather.outlook())
    assert len(calls) == 1

    async def down(key):
        calls.append(key)
        raise httpx.ConnectError("down")

    monkeypatch.setattr(weather, "_fetch_warnings", down)
    weather._cache.warn_next = 0
    again = asyncio.run(weather.outlook())
    assert again["warnings_checked"] and len(calls) == 2
    asyncio.run(weather.outlook())
    assert len(calls) == 2
    # 超過 2 小時都沒成功：不再套用，也標示沒有檢查
    weather._cache.warn_next = 0
    weather._cache.warn_got -= weather.WARN_STALE
    stale = asyncio.run(weather.outlook())
    assert not stale["warnings_checked"] and stale["warnings_enabled"]
    assert not any(d["veto"] for r in stale["regions"] for d in r["days"] if r["county"] == "南投縣")


def test_no_key_means_no_warning_request(monkeypatch, fresh_cache):
    regs, fcs = _fake_outlook(monkeypatch)

    async def ok(_regs):
        return fcs

    async def never(key):
        raise AssertionError("沒有金鑰時不該呼叫中央氣象署")

    monkeypatch.setattr(weather, "_fetch", ok)
    monkeypatch.setattr(weather, "_fetch_warnings", never)
    d = asyncio.run(weather.outlook())
    assert d["warnings_checked"] is False and d["warnings_enabled"] is False


def test_cwa_key_from_env_or_dotenv(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CWA_API_KEY", raising=False)
    monkeypatch.setattr(weather, "__file__", str(tmp_path / "pkg" / "src" / "weather.py"))  # 不讀到真正專案的 .env
    assert weather._cwa_key() == ""
    (tmp_path / ".env").write_text("# 註解\nCWA_API_KEY=CWA-FROM-FILE\n", encoding="utf-8")
    assert weather._cwa_key() == "CWA-FROM-FILE"
    monkeypatch.setenv("CWA_API_KEY", "CWA-FROM-ENV")
    assert weather._cwa_key() == "CWA-FROM-ENV"


def test_warning_request_sends_key_in_header(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["url"] = str(request.url)
        return httpx.Response(200, json=_warn_payload(("基隆市", "陸上強風", "2026-12-01 00:00:00", "2026-12-01 23:00:00")))

    real = httpx.AsyncClient
    monkeypatch.setattr(weather.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    w = asyncio.run(weather._fetch_warnings("CWA-SECRET"))
    assert seen["auth"] == "CWA-SECRET" and "CWA-SECRET" not in seen["url"]   # 金鑰不放網址
    assert w["基隆市"][0][0] == "陸上強風"
