"""登山口附近 Google 高評價美食（Places API 一律用假的回應，不連 Google）。"""

import asyncio
import datetime as dt

import httpx
import pytest
from starlette.testclient import TestClient

from hiking_mcp import extras, google_food, web

REAL_CLIENT = httpx.AsyncClient
TH = next(iter(extras.poi()["trailheads"]))  # 一個已知的登山口
LAT, LON = (float(x) for x in TH.split(","))


def place(name, rating, count, dlat=0.01, uri="https://maps.google.com/?cid=1"):
    return {"id": name, "displayName": {"text": name}, "rating": rating, "userRatingCount": count,
            "formattedAddress": "某路 1 號", "googleMapsUri": uri, "primaryTypeDisplayName": {"text": "餐廳"},
            "location": {"latitude": LAT + dlat, "longitude": LON}}


PAYLOAD = {"places": [
    place("好吃", 4.3, 2500), place("更好吃", 4.7, 1200), place("評論太少", 4.9, 300),
    place("分數太低", 3.9, 9000), place("太遠", 4.8, 5000, dlat=0.5), place("壞連結", 4.8, 5000, uri="javascript:x"),
    {"displayName": {"text": "壞資料"}, "rating": "x"},
]}


@pytest.fixture
def g(monkeypatch):
    monkeypatch.setattr(google_food, "_state", google_food._State())
    monkeypatch.setattr(google_food, "api_key", lambda: "G-TEST-KEY")
    monkeypatch.setattr(web, "LIMITS", web.RateLimiter())
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=PAYLOAD)

    real = REAL_CLIENT
    monkeypatch.setattr(google_food.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return seen


def test_pick_filters_and_sorts():
    out = google_food.pick(PAYLOAD, LAT, LON)
    assert [x["name"] for x in out] == ["更好吃", "好吃"]
    assert out[0]["reviews"] == 1200 and out[0]["dist_km"] == pytest.approx(1.1, abs=0.1)
    assert google_food.pick({"places": "x"}, LAT, LON) == [] and google_food.pick([], LAT, LON) == []


def test_request_uses_header_key_and_field_mask(g):
    out = asyncio.run(google_food.nearby(LAT, LON))
    assert [x["name"] for x in out] == ["更好吃", "好吃"]
    r = g[0]
    assert r.headers["x-goog-api-key"] == "G-TEST-KEY" and "G-TEST-KEY" not in str(r.url)
    assert "places.rating" in r.headers["x-goog-fieldmask"] and "places.userRatingCount" in r.headers["x-goog-fieldmask"]
    body = r.read().decode()
    assert '"minRating":4.0' in body.replace(" ", "") and '"includedType":"restaurant"' in body.replace(" ", "")


def test_cache_and_daily_cap(g, monkeypatch):
    asyncio.run(google_food.nearby(LAT, LON))
    asyncio.run(google_food.nearby(LAT, LON))
    assert len(g) == 1  # 1 小時內同一個登山口不重查
    monkeypatch.setenv("GOOGLE_PLACES_DAILY_CAP", "1")
    with pytest.raises(google_food.Unavailable) as e:
        asyncio.run(google_food.nearby(LAT + 0.1, LON))
    assert e.value.limited and len(g) == 1
    monkeypatch.setattr(google_food, "today_tw", lambda: dt.date(2099, 1, 1))  # 隔天重新計算
    asyncio.run(google_food.nearby(LAT + 0.1, LON))
    assert len(g) == 2


def test_google_error_is_reported_without_details(g, monkeypatch):
    real = REAL_CLIENT
    monkeypatch.setattr(google_food.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(403, json={"error": {"message": "key G-TEST-KEY bad"}})), **kw))
    with pytest.raises(google_food.Unavailable, match="HTTP 403") as e:
        asyncio.run(google_food.nearby(LAT, LON))
    assert "G-TEST-KEY" not in e.value.reason


def test_google_error_codes_logged_safely(g, monkeypatch):
    err = {"error": {"code": 400, "message": "API key not valid: G-TEST-KEY", "status": "INVALID_ARGUMENT", "details": [
        {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"},
        {"fieldViolations": [{"field": "location_bias.circle.radius"}, {"field": "bad value G-TEST-KEY"}]}]}}
    monkeypatch.setattr(google_food.httpx, "AsyncClient",
                        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(lambda r: httpx.Response(400, json=err)), **kw))
    with pytest.raises(google_food.Unavailable) as e:
        asyncio.run(google_food.nearby(LAT, LON))
    assert e.value.reason == "HTTP 400 INVALID_ARGUMENT API_KEY_INVALID location_bias.circle.radius"


def test_error_message_masks_keys_and_urls():
    msg = "Key G-TEST-KEY and AIzaSyABC_def-123 denied.\nSee https://console.cloud.google.com/x?project=1 now"
    r = httpx.Response(403, json={"error": {"message": msg}})
    out = google_food._error_message(r, "G-TEST-KEY")
    assert out == "Key <key> and <key> denied. See <url> now"
    assert google_food._error_message(httpx.Response(500, text="oops"), "k") == ""


def test_api_endpoint(g):
    c = TestClient(web.app)
    r = c.get(f"/api/poi/google?k={TH}")
    assert r.status_code == 200 and [x["name"] for x in r.json()["places"]] == ["更好吃", "好吃"]
    assert r.headers["cache-control"].startswith("private")
    assert c.get("/api/poi/google?k=25.00000,121.00000").status_code == 404   # 不是已知登山口
    assert c.get("/api/poi/google?k=abc").status_code == 404
    assert 'data-google="1"' in c.get("/").text


def test_api_disabled_without_key(monkeypatch):
    monkeypatch.setattr(google_food, "api_key", lambda: "")
    c = TestClient(web.app)
    assert c.get(f"/api/poi/google?k={TH}").json() == {"enabled": False}
    assert 'data-google="0"' in c.get("/").text


def test_api_rate_limited_per_ip(g, monkeypatch):
    monkeypatch.setattr(web, "LIMIT_GOOGLE", (2, 3600))
    c = TestClient(web.app)
    assert [c.get(f"/api/poi/google?k={TH}").status_code for _ in range(3)] == [200, 200, 429]


def test_failed_query_not_counted_once(g, monkeypatch):
    calls = []

    def bad(request):
        calls.append(1)
        return httpx.Response(500)

    monkeypatch.setattr(google_food.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(bad), **kw))

    async def many():
        return await asyncio.gather(*(google_food.nearby(LAT, LON) for _ in range(3)), return_exceptions=True)

    out = asyncio.run(many())
    assert len(calls) == 1 and all(isinstance(x, google_food.Unavailable) for x in out)  # 同時的查詢共用一次
    assert google_food._state.used == 0                                                  # 失敗的不算，也不會退成負的
