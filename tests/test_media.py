"""步道介紹與照片（維基百科、維基共享資源）：一律用假的回應，不連外。"""

import asyncio

import httpx
import pytest
from starlette.testclient import TestClient

from hiking_mcp import media, web

pytestmark = pytest.mark.real_media
REAL_CLIENT = httpx.AsyncClient
LAT, LON = 25.1787, 121.5222

SUMMARY = {"type": "standard", "title": "大屯山", "extract": "大屯山位於陽明山國家公園內。" * 3,
           "coordinates": {"lat": 25.18, "lon": 121.52},
           "content_urls": {"desktop": {"page": "https://zh.wikipedia.org/wiki/%E5%A4%A7%E5%B1%AF%E5%B1%B1"}}}


def photo(i, mime="image/jpeg", host="thumb.wikimedia.org", lic="CC BY 4.0"):
    return {"index": i, "title": f"File:p{i}.jpg", "imageinfo": [{
        "mime": mime, "thumburl": f"https://{host}/wikipedia/commons/thumb/a/ab/p{i}.jpg/480px-p{i}.jpg?utm_source=x",
        "descriptionurl": f"https://commons.wikimedia.org/wiki/File:p{i}.jpg",
        "extmetadata": {"Artist": {"value": '<a href="//x">攝影者 <b>甲</b></a>'}, "LicenseShortName": {"value": lic},
                        "ObjectName": {"value": f"照片{i}"}}}]}


COMMONS = {"query": {"pages": [photo(2), photo(1), photo(3, mime="video/webm"), photo(4, host="evil.example"),
                               photo(5, lic="")] + [photo(i) for i in range(10, 20)]}}


@pytest.fixture
def stub(monkeypatch):
    media._cache.clear()
    seen = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        if "wikipedia.org" in r.url.host:
            return httpx.Response(200, json=SUMMARY)
        return httpx.Response(200, json=COMMONS)

    monkeypatch.setattr(media.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(web, "LIMITS", web.RateLimiter())
    return seen


def test_pick_intro_checks_type_and_place():
    assert media.pick_intro(SUMMARY, LAT, LON)["title"] == "大屯山"
    assert media.pick_intro({**SUMMARY, "type": "disambiguation"}, LAT, LON) is None
    assert media.pick_intro(SUMMARY, 22.6, 120.3) is None                  # 同名但在高雄：不是這座山
    assert len(media.pick_intro({**SUMMARY, "extract": "字" * 800}, LAT, LON)["text"]) <= 321


def test_pick_photos_filters_and_cleans():
    out = media.pick_photos(COMMONS)
    assert [x["title"] for x in out[:2]] == ["照片1", "照片2"]               # 依距離排序
    assert len(out) == media.MAX_PHOTOS
    assert all(x["thumb"].startswith("https://thumb.wikimedia.org/") and "utm_" not in x["thumb"] for x in out)
    assert out[0]["author"] == "攝影者 甲"                                   # HTML 拿掉
    assert not any("p3" in x["thumb"] or "p4" in x["thumb"] or "p5" in x["thumb"] for x in out)


def test_endpoint_takes_kind_and_id_only(stub):
    c = TestClient(web.app)
    r = c.get("/api/media?kind=small&id=1")                                  # 小百岳 #1 大屯山
    assert r.status_code == 200 and r.json()["intro"]["license"] == "CC BY-SA 4.0" and len(r.json()["photos"]) == 6
    assert r.headers["cache-control"] == "public, max-age=86400"
    n = len(stub)
    c.get("/api/media?kind=small&id=1")
    assert len(stub) == n                                                    # 一天內同一處不重查
    assert all(x.headers["user-agent"].startswith("hiking-mcp/") for x in stub)
    assert "%E5%A4%A7%E5%B1%AF%E5%B1%B1" in str(stub[0].url)                 # 名稱由伺服器自己的資料查出
    assert c.get("/api/media?kind=small&id=99999").status_code == 404
    assert c.get("/api/media?kind=evil&id=1").status_code == 404
    assert c.get("/api/media?name=%E4%BB%BB%E6%84%8F&lat=25&lon=121").status_code == 404   # 不再接受任意名稱


def test_attribution_prefers_attribution_field():
    p = photo(1)
    p["imageinfo"][0]["extmetadata"]["Attribution"] = {"value": "請署名：乙"}
    p["imageinfo"][0]["extmetadata"]["LicenseUrl"] = {"value": "https://creativecommons.org/licenses/by/4.0"}
    out = media.pick_photos({"query": {"pages": [p]}})
    assert out[0]["author"] == "請署名：乙" and out[0]["license_url"].startswith("https://creativecommons.org/")
    assert media.pick_photos({"query": {"pages": ["x", {"imageinfo": {"bad": 1}}]}}) == []   # 格式不對就當沒有
    assert media.pick_photos(["not", "a", "dict"]) == []


def test_intro_without_coordinates_must_mention_name():
    no_coord = {**SUMMARY, "coordinates": None}
    assert media.pick_intro(no_coord, LAT, LON, "大屯山") is not None
    assert media.pick_intro(no_coord, LAT, LON, "別的山") is None
    assert media.pick_intro({**SUMMARY, "extract": "字" * 800}, LAT, LON)["excerpt"] is True


def test_failures_cached_briefly_and_upstream_capped(monkeypatch):
    media._cache.clear()
    calls = []

    def flaky(r):
        calls.append(r)
        return httpx.Response(429)

    monkeypatch.setattr(media.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(flaky), **kw))
    out = asyncio.run(media.trail_media("某山", LAT, LON))
    assert out["ok"] is False and media._cache[("某山", round(LAT, 3), round(LON, 3))][1] == media.FAIL_TTL
    monkeypatch.setattr(media, "_upstream", {"app": [], "seo": []})
    monkeypatch.setattr(media, "UPSTREAM_PER_MIN", {"app": 5, "seo": 1})
    asyncio.run(media.trail_media("甲山", LAT, LON, budget="seo"))
    n = len(calls)
    out = asyncio.run(media.trail_media("乙山", LAT, LON, budget="seo"))    # 介紹頁的額度用完：先不查
    assert len(calls) == n and out["ok"] is False
    assert ("乙山", round(LAT, 3), round(LON, 3)) not in media._cache        # 額度用完不記，之後還能查
    asyncio.run(media.trail_media("丙山", LAT, LON))                          # App 的額度不受影響
    assert len(calls) > n


def test_result_cached_even_if_caller_gives_up(stub):
    async def go():
        try:
            await asyncio.wait_for(media.trail_media("大屯山", LAT, LON), timeout=0.000001)
        except asyncio.TimeoutError:
            pass
        await asyncio.sleep(0.2)                                             # 背景的查詢繼續跑完
    asyncio.run(go())
    assert ("大屯山", round(LAT, 3), round(LON, 3)) in media._cache


def test_upstream_failure_returns_empty(monkeypatch):
    media._cache.clear()
    monkeypatch.setattr(media.httpx, "AsyncClient",
                        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(lambda r: httpx.Response(500)), **kw))
    out = asyncio.run(media.trail_media("某山", LAT, LON))
    assert out["intro"] is None and out["photos"] == []


def test_csp_allows_wikimedia_images():
    csp = TestClient(web.app).get("/").headers["content-security-policy"]
    assert "https://upload.wikimedia.org" in csp and "https://thumb.wikimedia.org" in csp



def test_share_page_has_preview_tags_and_redirect(stub):
    c = TestClient(web.app)
    r = c.get("/s/small/1", follow_redirects=False)
    t = r.text
    assert r.status_code == 200 and "<title>大屯山｜小百岳｜台灣登山資訊</title>" in t
    assert 'property="og:title" content="大屯山｜小百岳｜台灣登山資訊"' in t
    assert 'property="og:image" content="http://testserver/og/small/1.jpg"' in t          # 預覽圖由本站轉提供
    assert 'http-equiv="refresh" content="0; url=/?share=small:1#small=1"' in t
    assert "<script" not in t and "default-src 'none'" in r.headers["content-security-policy"]
    assert c.get("/s/evil/1", follow_redirects=False).status_code == 302
    assert c.get("/s/baiyue/%E7%8E%89%E5%B1%B1", follow_redirects=False).status_code == 200


def test_share_page_escapes_names(monkeypatch, stub):
    monkeypatch.setattr(web, "_media_targets", lambda: {("small", "1"): ('<b>"x"</b>', 25.0, 121.5)})
    t = TestClient(web.app).get("/s/small/1").text
    assert "<b>" not in t and "&lt;b&gt;" in t



def test_og_image_proxied_with_our_user_agent(stub, monkeypatch):
    """LINE、FB 抓預覽圖會被維基媒體擋；本站代抓，只抓維基媒體主機，快取起來。"""
    media._og_cache.clear()
    monkeypatch.setattr(media, "_og_fetches", [])
    seen = []

    def handler(r):
        seen.append(r)
        if "wikipedia.org" in r.url.host:
            return httpx.Response(200, json=SUMMARY)
        if "commons.wikimedia.org" in r.url.host:
            return httpx.Response(200, json=COMMONS)
        return httpx.Response(200, content=bytes([0xFF, 0xD8]) + b"jpeg", headers={"content-type": "image/jpeg"})

    monkeypatch.setattr(media.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    c = TestClient(web.app)
    r = c.get("/og/small/1.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content.startswith(bytes([0xFF, 0xD8]))
    img = [x for x in seen if x.url.host.endswith("wikimedia.org") and "/thumb/" in x.url.path]
    assert img and img[0].headers["user-agent"].startswith("hiking-mcp/") and img[0].url.host in media.IMAGE_HOSTS
    n = len(seen)
    c.get("/og/small/1.jpg")
    assert len([x for x in seen[n:] if "/thumb/" in x.url.path]) == 0                 # 第二次用快取
    assert c.get("/og/evil/1.jpg").status_code == 404
    assert asyncio.run(media.og_image("https://evil.example/x.jpg")) is None
