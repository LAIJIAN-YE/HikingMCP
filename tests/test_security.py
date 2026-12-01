"""資安審查後的修正（不連網）。"""

import base64
import hashlib
import re
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from hiking_mcp import parsers as p
from hiking_mcp import web
from hiking_mcp.baiyue import plan_peaks
from hiking_mcp.parsers import Cabin

FX = Path(__file__).parent / "fixtures"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HIKING_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HIKING_TRUST_PROXY", "1")
    routes = p.parse_routes((FX / "open_all.html").read_text(encoding="utf-8"))
    plans = plan_peaks(routes, {})

    async def fake_baiyue():
        return plans

    async def fake_cabins(park):
        return [Cabin(name="排雲山莊", weekday_capacity=["136", "0"], holiday_capacity=["136", "0"], note="")]

    calls = []

    async def fake_fetch(park, cabin, year, month):
        calls.append((park, cabin, year, month))
        return {"park": park, "cabin": cabin, "month": f"{year}-{month:02d}", "queried_at": "x", "days": []}

    monkeypatch.setattr(web._shared, "baiyue", fake_baiyue)
    monkeypatch.setattr(web._shared, "cabins", fake_cabins)
    monkeypatch.setattr(web, "_fetch_calendar", fake_fetch)
    monkeypatch.setattr(web, "STORE", web.CalendarStore(None))
    web.LIMITS = web.RateLimiter()
    with TestClient(web.app) as c:
        c.calls = calls
        yield c


# ---- X-Forwarded-For 偽造

def test_client_ip_uses_rightmost_forwarded_hop(client):
    # 每次換左邊的偽造值，右邊（代理看到的真實 IP）一樣 → 仍然被限制
    statuses = [
        client.post("/api/users", headers={"X-Forwarded-For": f"10.0.0.{i}, 203.0.113.7"}).status_code
        for i in range(7)
    ]
    assert statuses == [200] * 5 + [429] * 2


def test_rate_limiter_drops_idle_keys():
    rl = web.RateLimiter()
    rl.MAX_KEYS = 10
    for i in range(30):
        rl.allow("x", f"ip{i}", 5, 0.0001)
    assert len(rl._hits) <= 11


# ---- 請求大小與格式

def test_progress_put_rejects_large_body(client):
    code = client.post("/api/users").json()["code"]
    big = '{"climbed": {"' + "x" * (web.MAX_BODY + 10) + '": {}}}'
    r = client.put("/api/progress", headers={"X-Hike-Code": code, "Content-Type": "application/json"}, content=big)
    assert r.status_code == 413


@pytest.mark.parametrize("body", ['{"climbed": {"雪山": {"date": 5}}}', '{"climbed": []}', '[1]', '{"climbed": {"雪山": "x"}}', "not json"])
def test_progress_put_bad_shapes_are_400_not_500(client, body):
    code = client.post("/api/users").json()["code"]
    r = client.put("/api/progress", headers={"X-Hike-Code": code, "Content-Type": "application/json"}, content=body)
    assert r.status_code == 400


# ---- 月曆參數

def test_calendar_rejects_unknown_cabin_and_year(client):
    this_year = web.dt.date.today().year
    ok = client.get("/api/calendar", params={"park": "玉山", "cabin": "排雲山莊", "year": this_year, "month": 12})
    assert ok.status_code == 200
    assert client.get("/api/calendar", params={"park": "玉山", "cabin": "排雲山莊A", "year": this_year, "month": 12}).status_code == 400
    assert client.get("/api/calendar", params={"park": "玉山", "cabin": "排雲山莊", "year": 2099, "month": 1}).status_code == 400
    assert client.calls == [("玉山", "排雲山莊", this_year, 12)]  # 錯的請求不會碰到官網


def test_calendar_store_is_capped():
    store = web.CalendarStore(None)
    store.MAX_ENTRIES = 5

    async def run():
        async def fake(park, cabin, year, month):
            return {"days": []}
        web_fetch = web._fetch_calendar
        web._fetch_calendar = fake
        try:
            for m in range(1, 13):
                await store.get("玉山", "排雲山莊", 2026, m)
        finally:
            web._fetch_calendar = web_fetch

    import asyncio
    asyncio.run(run())
    assert len(store.data) <= 5


# ---- 安全標頭與 CSP

def test_security_headers_and_csp_match_inline_script(client):
    r = client.get("/")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-frame-options"] == "DENY"
    csp = r.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
    scripts = re.findall(r"<script>(.*?)</script>", r.text, flags=re.S)
    assert scripts
    for s in scripts:
        h = base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()
        assert f"'sha256-{h}'" in csp
    assert "'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]
    api = client.get("/healthz")
    assert api.headers["x-content-type-options"] == "nosniff"


def test_api_responses_not_cached(client):
    code = client.post("/api/users").json()["code"]
    r = client.get("/api/progress", headers={"X-Hike-Code": code})
    assert r.headers["cache-control"] == "no-store"


def test_error_messages_do_not_leak_paths(client, monkeypatch):
    def boom():
        raise OSError("/tmp/secret/path/users/abc.json")

    monkeypatch.setattr(web, "create_user", boom)
    r = client.post("/api/users")
    assert r.status_code == 500 and "/tmp" not in r.text


# ---- 只接受一站式服務網的連結

@pytest.mark.parametrize("href,ok", [
    ("apply_1.aspx?search=99", True),
    ("javascript:alert(1)//sdate=2026-12-02", False),
    ("https://evil.example/x", False),
    (" JAVASCRIPT:alert(1)", False),
])
def test_abs_only_allows_portal_urls(href, ok):
    out = p._abs(href)
    assert (out.startswith("https://hike.taiwan.gov.tw/")) is ok
    if not ok:
        assert out == ""


def test_index_etag_and_304():
    """首頁有 ETag；瀏覽器帶同一個 ETag 再問時回 304、不重送內容；仍然帶 CSP。"""
    c = TestClient(web.app)
    r = c.get("/")
    etag = r.headers["etag"]
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache" and "text/html" in r.headers["content-type"]
    r2 = c.get("/", headers={"If-None-Match": etag})
    assert r2.status_code == 304 and r2.content == b"" and "content-security-policy" in r2.headers
    assert c.get("/", headers={"If-None-Match": '"old"'}).status_code == 200
    assert c.get("/", headers={"If-None-Match": "W/" + etag}).status_code == 304          # Cloudflare 改成的弱 ETag
    assert c.get("/", headers={"If-None-Match": '"old", ' + etag}).status_code == 304


def test_seo_tags_robots_and_sitemap(monkeypatch):
    """讓 Google 找得到：首頁有說明、關鍵字、canonical、結構化資料；robots.txt 指向 sitemap、不爬 API。"""
    c = TestClient(web.app)
    html = c.get("/").text
    assert '<meta name="description" content="一站查台灣登山' in html and 'name="keywords"' in html
    assert '<link rel="canonical" href="https://hiking-web.onrender.com/">' in html
    assert '"@type":"WebSite"' in html and "google-site-verification" not in html   # 沒設驗證碼就不放
    r = c.get("/robots.txt")
    assert "Disallow: /api/" in r.text and "Sitemap: https://hiking-web.onrender.com/sitemap.xml" in r.text
    assert "<loc>https://hiking-web.onrender.com/</loc>" in c.get("/sitemap.xml").text
    monkeypatch.setenv("GOOGLE_SITE_VERIFICATION", "abcDEF_123-xyz")
    web._INDEX_CACHE.clear()
    assert '<meta name="google-site-verification" content="abcDEF_123-xyz">' in c.get("/").text
    monkeypatch.setenv("GOOGLE_SITE_VERIFICATION", '"><script>x</script>')
    web._INDEX_CACHE.clear()
    assert "<script>x" not in c.get("/").text
    web._INDEX_CACHE.clear()
