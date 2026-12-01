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


BROWSER_KEY = "AIza" + "B" * 35


@pytest.fixture
def gmap(g, monkeypatch):
    monkeypatch.setattr(google_food, "browser_key", lambda: BROWSER_KEY)
    return g


REAL_BROWSER_KEY = google_food.browser_key


def test_browser_key_validated(monkeypatch):
    monkeypatch.setattr(google_food, "browser_key", REAL_BROWSER_KEY)
    monkeypatch.setattr(google_food, "_setting", lambda n: __import__("os").environ.get(n, ""))
    google_food.browser_key.cache_clear()
    monkeypatch.setenv("GOOGLE_MAPS_BROWSER_KEY", '"><script>alert(1)</script>')
    assert google_food.browser_key() == ""
    google_food.browser_key.cache_clear()
    monkeypatch.setenv("GOOGLE_MAPS_BROWSER_KEY", BROWSER_KEY)
    assert google_food.browser_key() == BROWSER_KEY
    google_food.browser_key.cache_clear()


def test_index_injects_browser_key_and_widens_csp_only_when_set(gmap, monkeypatch):
    c = TestClient(web.app)
    r = c.get("/")
    assert f'data-gmapkey="{BROWSER_KEY}"' in r.text
    csp = r.headers["content-security-policy"]
    assert "https://maps.googleapis.com" in csp and "frame-src https://*.google.com" in csp and "unsafe-eval" not in csp
    assert "'strict-dynamic'" in csp and "*.googleapis.com https" not in csp.split("script-src")[1].split(";")[0]
    assert r.headers["referrer-policy"] == "strict-origin"   # 金鑰的網址限制需要來源網域
    monkeypatch.setattr(google_food, "browser_key", lambda: "")
    r = c.get("/")
    assert 'data-gmapkey=""' in r.text and "googleapis.com https://*" not in r.headers["content-security-policy"]
    assert "frame-src 'none'" in r.headers["content-security-policy"]
    assert "strict-dynamic" not in r.headers["content-security-policy"]
    assert r.headers["referrer-policy"] == "no-referrer"


def test_food_map_endpoint(gmap):
    c = TestClient(web.app)
    r = c.get(f"/api/food/google?lat={LAT + 0.004}&lon={LON - 0.003}")
    assert r.status_code == 200 and [x["name"] for x in r.json()["places"]]
    la, lo = r.json()["center"]
    assert abs(la / 0.02 - round(la / 0.02)) < 1e-6 and abs(lo / 0.02 - round(lo / 0.02)) < 1e-6  # 對齊格子
    assert r.headers["cache-control"].startswith("private")
    assert c.get("/api/food/google?lat=24.43&lon=118.32").status_code == 404   # 金門
    assert c.get("/api/food/google?lat=22.05&lon=121.55").status_code == 404   # 蘭嶼
    assert c.get("/api/food/google?lat=35&lon=139").status_code == 404
    assert c.get("/api/food/google?lat=nan&lon=121").status_code == 404
    assert c.get("/api/food/google?lat=abc&lon=121").status_code == 400


def test_food_map_shares_limits(gmap, monkeypatch):
    monkeypatch.setattr(web, "LIMIT_GOOGLE", (2, 3600))
    c = TestClient(web.app)
    codes = [c.get(f"/api/poi/google?k={TH}").status_code, c.get(f"/api/food/google?lat={LAT}&lon={LON}").status_code,
             c.get(f"/api/food/google?lat={LAT + 0.1}&lon={LON}").status_code]
    assert codes == [200, 200, 429]


def test_food_map_disabled_without_browser_key(g):
    assert TestClient(web.app).get(f"/api/food/google?lat={LAT}&lon={LON}").json() == {"enabled": False}


def test_server_key_never_used_as_browser_key(monkeypatch):
    monkeypatch.setattr(google_food, "browser_key", REAL_BROWSER_KEY)
    monkeypatch.setattr(google_food, "_setting", lambda n: __import__("os").environ.get(n, ""))
    google_food.browser_key.cache_clear()
    monkeypatch.setattr(google_food, "api_key", lambda: BROWSER_KEY)
    monkeypatch.setenv("GOOGLE_MAPS_BROWSER_KEY", BROWSER_KEY)
    assert google_food.browser_key() == ""
    google_food.browser_key.cache_clear()


def test_ipv6_clients_limited_per_64(monkeypatch):
    from starlette.requests import Request

    def req(ip):
        return Request({"type": "http", "headers": [], "client": (ip, 1)})

    assert web._client_ip(req("2001:db8:1:2:aaaa::1")) == web._client_ip(req("2001:db8:1:2:bbbb::9")) == "2001:db8:1:2::/64"
    assert web._client_ip(req("2001:db8:1:3::1")) != web._client_ip(req("2001:db8:1:2::1"))
    assert web._client_ip(req("203.0.113.5")) == "203.0.113.5"


def test_snack_kind_query_and_filter(gmap):
    payload = {"places": [
        {**place("夜市", 4.5, 50000), "types": ["tourist_attraction", "food", "point_of_interest"]},
        {**place("蚵仔煎", 4.6, 3000), "types": ["food", "restaurant"]},
        {**place("書店", 4.8, 3000), "types": ["book_store"]},
    ]}
    assert [x["name"] for x in google_food.pick(payload, LAT, LON, "snack")] == ["蚵仔煎"]
    assert [x["name"] for x in google_food.pick(payload, LAT, LON)] == ["書店", "蚵仔煎", "夜市"]  # 餐廳靠 includedType 過濾
    c = TestClient(web.app)
    r = c.get(f"/api/food/google?kind=snack&lat={LAT}&lon={LON}")
    assert r.status_code == 200 and r.json()["kind"] == "snack"
    body = gmap[-1].read().decode()
    assert '"textQuery":"小吃"' in body.replace(" ", "") and "includedType" not in body
    assert "places.types" in gmap[-1].headers["x-goog-fieldmask"]
    c.get(f"/api/food/google?kind=restaurant&lat={LAT}&lon={LON}")
    assert len(gmap) == 2                                                     # 種類不同，各自查一次
    assert c.get(f"/api/food/google?kind=bar&lat={LAT}&lon={LON}").status_code == 400


def test_mask_ip_hides_most_of_the_address():
    assert web._mask_ip("203.0.113.57") == "203.0.x.x"
    assert web._mask_ip(" 2001:db8:1:2::9") == "2001:db8:…"
    assert web._mask_ip("nonsense") == "?"


def test_client_ip_skips_render_and_cloudflare(monkeypatch):
    """Render 上的 X-Forwarded-For：訪客, Cloudflare, Render 內部。次數限制要算到訪客，不能算到共用的代理位址。"""
    from starlette.requests import Request
    monkeypatch.setenv("HIKING_TRUST_PROXY", "1")

    def req(xff):
        return Request({"type": "http", "headers": [(b"x-forwarded-for", xff.encode())], "client": ("10.0.0.5", 1)})

    assert web._client_ip(req("61.221.10.20, 104.23.1.2, 10.26.3.4")) == "61.221.10.20"
    assert web._client_ip(req("1.2.3.4, 61.221.10.20, 104.22.5.6, 10.30.1.1")) == "61.221.10.20"   # 最左邊偽造的不採用
    assert web._client_ip(req("70.1.1.1, 104.23.1.2, 10.26.3.4")) != web._client_ip(req("80.1.1.1, 104.23.1.2, 10.26.3.4"))
    assert web._client_ip(req("2400:4050:1:2::9, 2606:4700::1, 10.26.3.4")) == "2400:4050:1:2::/64"
    assert web._client_ip(req("10.26.3.4")) == "10.26.3.4"                                          # 全是代理：退回最右邊
    # 從 Cloudflare Workers 發的請求：Worker 的出口位址就是訪客，不能再往左採用它自己填的位址
    assert web._client_ip(req("9.9.9.9, 2a06:98c0::1, 104.23.1.2, 10.26.3.4")) == "2a06:98c0::/64"


def test_rate_limiter_overflow_keeps_recent_keys(monkeypatch):
    lim = web.RateLimiter()
    monkeypatch.setattr(web.RateLimiter, "MAX_KEYS", 10)
    for i in range(3):
        assert lim.allow("b", "victim", 3, 3600)
    assert not lim.allow("b", "victim", 3, 3600)
    for i in range(30):                                   # 大量不同的鍵把表撐爆
        lim.allow("b", f"x{i}", 3, 3600)
    assert len(lim._hits) <= 10


def test_remaining_quota_shown_and_counted(gmap, monkeypatch):
    monkeypatch.setenv("GOOGLE_PLACES_DAILY_CAP", "3")
    c = TestClient(web.app)
    assert c.get("/api/google/quota").json() == {"remaining": 3, "cap": 3}
    r = c.get(f"/api/food/google?lat={LAT}&lon={LON}")
    assert r.json()["remaining"] == 2
    assert c.get(f"/api/food/google?lat={LAT}&lon={LON}").json()["remaining"] == 2   # 同一區 1 小時內不再算
    assert c.get(f"/api/poi/google?k={TH}").json()["remaining"] in (1, 2)
    assert len(gmap) <= 2


def test_quota_endpoint_disabled_without_key():
    assert TestClient(web.app).get("/api/google/quota").status_code == 404


def test_snack_needs_500_reviews_and_stays_in_district(gmap):
    payload = {"places": [
        {**place("五百則", 4.5, 600), "types": ["food"]},
        {**place("太遠", 4.6, 3000, dlat=0.06), "types": ["food"]},     # 約 6.7 公里：超過一個區
        {**place("太少", 4.8, 300), "types": ["food"]},
    ]}
    assert [x["name"] for x in google_food.pick(payload, LAT, LON, "snack")] == ["五百則"]
    assert [x["name"] for x in google_food.pick(payload, LAT, LON, "restaurant")] == ["太遠"]   # 餐廳仍要 1,000 則
    r = TestClient(web.app).get(f"/api/food/google?kind=snack&lat={LAT}&lon={LON}")
    assert r.json()["min_reviews"] == 500 and r.json()["max_km"] == 4.5
    body = gmap[-1].read().decode()
    assert "locationRestriction" in body and "locationBias" not in body          # 硬限制在附近約 4 公里的方框
    TestClient(web.app).get(f"/api/food/google?kind=restaurant&lat={LAT + 0.1}&lon={LON}")
    assert "locationBias" in gmap[-1].read().decode()
