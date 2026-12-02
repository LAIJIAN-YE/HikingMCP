"""每座山、每條步道的介紹頁（給 Google 收錄）：內容、標記、安全標頭、sitemap。"""

import re

from starlette.testclient import TestClient

from hiking_mcp import media, seo_pages, web

C = TestClient(web.app)


def test_entries_cover_main_kinds():
    e = seo_pages.entries()
    kinds = {k for k, _ in e}
    assert {"baiyue", "small", "trail", "hot", "mid"} <= kinds
    assert ("baiyue", "玉山") in e and ("small", "1") in e
    assert not any(k == "osm" for k, _ in e)                                  # OSM 步道內容太少，不做頁面


def test_page_content_and_tags():
    r = C.get("/p/small/1")
    t = r.text
    assert r.status_code == 200
    assert "<title>大屯山｜小百岳登山步道、路線與天氣｜台灣登山資訊</title>" in t
    assert '<link rel="canonical" href="https://hiking-web.onrender.com/p/small/1">' in t
    assert re.search(r'<meta name="description" content="大屯山是台灣小百岳第 1 號', t)
    assert "<h1>大屯山</h1>" in t and "登頂路線" in t and 'href="/#small=1"' in t
    assert '"@type": "TouristAttraction"' in t and '"@type": "BreadcrumbList"' in t
    assert "<script>" not in t                                                # 只有 JSON-LD，沒有會執行的程式
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "script-src" not in csp
    assert "附近的山與步道" in t and t.count('<a href="/p/') >= 8


def test_baiyue_and_trail_pages():
    assert "百岳登山路線、天氣、山屋與入山申請" in C.get("/p/baiyue/%E7%8E%89%E5%B1%B1").text
    t = C.get("/p/trail/002").text
    assert "步道介紹、路線長度、難度與交通" in t and "南澳古道" in t


def test_unknown_page_redirects_to_directory():
    r = C.get("/p/small/99999", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/p/"


def test_directory_and_sitemap_list_every_page():
    t = C.get("/p/").text
    assert "山與步道總覽" in t and 'href="/p/baiyue/%E7%8E%89%E5%B1%B1"' in t
    sm = C.get("/sitemap.xml").text
    n = len(seo_pages.entries())
    assert sm.count("<url>") == n + 2 + len(seo_pages.TOPICS) and "<loc>https://hiking-web.onrender.com/p/small/1</loc>" in sm


def test_names_and_json_ld_are_escaped(monkeypatch):
    bad = {"kind": "small", "key": "1", "name": '</script><img src=x onerror=alert(1)>"', "lat": 25.0, "lon": 121.5,
           "region": "<b>", "facts": [("海拔", "<i>1</i>")], "routes": ["<u>路</u>"], "lead": "<s>x</s>"}
    monkeypatch.setattr(seo_pages, "entries", lambda: {("small", "1"): bad})
    t = C.get("/p/small/1").text
    assert "<img src=x" not in t and "</script><img" not in t and "<i>1</i>" not in t and "<u>路</u>" not in t
    assert "\\u003c/script>" in t                                             # JSON-LD 裡的 < 有換掉


def test_share_page_points_canonical_to_intro_page(monkeypatch):
    async def empty(name, lat, lon):
        return {"intro": None, "photos": [], "ok": True}
    monkeypatch.setattr(media, "trail_media", empty)
    t = C.get("/s/small/1", follow_redirects=False).text
    assert '<link rel="canonical" href="https://hiking-web.onrender.com/p/small/1">' in t


def test_home_links_to_popular_pages():
    t = C.get("/").text
    for href in ("/p/baiyue/%E7%8E%89%E5%B1%B1", "/p/small/1", "/p/"):
        assert f'href="{href}"' in t
    for k, key in (("baiyue", "雪山"), ("baiyue", "合歡山"), ("small", "2"), ("small", "34"), ("trail", "002")):
        assert (k, key) in seo_pages.entries()                                 # 首頁的熱門連結都真的有頁面



def test_wording_only_claims_what_exists():
    hot = next(e for (k, _), e in seo_pages.entries().items() if k == "hot")
    t = C.get(f"/p/hot/{hot['key']}").text
    assert "山屋與營地剩餘名額" not in t and "GPX" not in t and "安全提醒" in t
    assert "入山入園申請資訊" in C.get("/p/baiyue/%E7%8E%89%E5%B1%B1").text
    assert "入山申請資訊｜" in C.get("/p/baiyue/%E7%8E%89%E5%B1%B1").text
    assert all("  公尺" not in e["lead"] and "位於。" not in e["lead"] for e in seo_pages.entries().values())


def test_seo_pages_degrade_when_crawled_fast(monkeypatch):
    calls = []

    async def fake(name, lat, lon, budget="app"):
        calls.append(budget)
        return {"intro": None, "photos": [], "ok": True}
    monkeypatch.setattr(media, "trail_media", fake)
    monkeypatch.setattr(web, "LIMITS", web.RateLimiter())
    keys = [k for k in seo_pages.entries() if k[0] == "small"][:12]
    codes = [C.get(f"/p/small/{k}").status_code for _, k in keys]
    assert codes == [200] * 12                                               # 爬太快照樣給頁面
    assert calls == ["seo"] * 10                                             # 只是超過的不去查維基媒體


# ---- 熱門主題頁與介紹頁的本站獨有資料 ----

def test_topic_pages_render_and_are_listed():
    for slug, name in seo_pages.TOPICS.items():
        r = C.get(f"/g/{slug}")
        assert r.status_code == 200, slug
        t = r.text
        assert f'<link rel="canonical" href="https://hiking-web.onrender.com/g/{slug}">' in t
        assert "<script>" not in t and "default-src 'none'" in r.headers["content-security-policy"]
    assert C.get("/g/nope", follow_redirects=False).headers["location"] == "/p/#guides"
    sm = C.get("/sitemap.xml").text
    assert all(f"/g/{s}</loc>" in sm for s in seo_pages.TOPICS)
    assert "/g/paiyun-lottery" in C.get("/p/").text


def test_paiyun_page_has_dates_from_official_rules():
    t = C.get("/g/paiyun-lottery").text
    assert "入園日前 2 個月" in t and "前 1 個月公開抽籤" in t and "入園日前 5 天" in t
    assert t.count("<tr><td>") >= 4                                          # 用今天算的週六例子


def test_intro_page_shows_walking_time_and_topics():
    t = C.get("/p/baiyue/%E7%8E%89%E5%B1%B1").text
    assert "預估步行時間" in t and "來回總步行時間約" in t
    assert 'href="/g/paiyun-lottery"' in t and 'href="/g/grades"' in t
    assert "預估步行時間" in C.get("/p/small/1").text
    assert seo_pages.hours(1.75) == "1 小時 45 分" and seo_pages.hours(0.4) == "25 分" and seo_pages.hours(2) == "2 小時"


def test_intro_page_live_weather_and_cabins_only_from_cache(monkeypatch):
    # 沒有快取：不顯示，也不會去抓
    monkeypatch.setattr(web.weather._cache, "data", None)
    monkeypatch.setattr(web.STORE, "data", {})
    t = C.get("/p/baiyue/%E7%8E%89%E5%B1%B1").text
    assert "<h2>未來 7 天登山天氣" not in t and "山屋近期名額" not in t
    today = web.today_tw()
    day = (today + web.dt.timedelta(days=6)).isoformat()
    monkeypatch.setattr(web.weather._cache, "data", {"source": "測試來源", "updated": "now", "regions": [
        {"kind": "baiyue", "name": "玉山群峰", "peaks": ["玉山"], "ele": 3952,
         "days": [{"date": day, "score": 88, "level": "good", "reasons": ["<b>雲</b>"]}]}]})
    monkeypatch.setattr(web.STORE, "data", {web.STORE.key("玉山", "排雲山莊", *map(int, day.split("-")[:2])): {
        "at": web.time.time(), "payload": {"queried_at": "q", "days": [{"date": day, "status": "有餘額", "beds": 7, "tents": 0}]}}})
    t = C.get("/p/baiyue/%E7%8E%89%E5%B1%B1").text
    assert "<h2>未來 7 天登山天氣" in t and "適合" in t and "&lt;b&gt;雲" in t and "<b>雲" not in t
    assert "山屋近期名額" in t and "排雲山莊" in t and "床 7" in t
    assert "床 7" in C.get("/g/paiyun-lottery").text
