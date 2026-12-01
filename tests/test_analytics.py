"""Google Analytics 4：有設定評估 ID 才載入；CSP 只在那時放行 GA 網域；格式不對就不放。"""

from starlette.testclient import TestClient

from hiking_mcp import web

C = TestClient(web.app)


def _home():
    web._INDEX_CACHE.clear()
    r = C.get("/")
    web._INDEX_CACHE.clear()
    return r


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("GA_MEASUREMENT_ID", raising=False)
    r = _home()
    assert 'data-ga=""' in r.text and "googletagmanager" not in r.headers["content-security-policy"]
    seo = C.get("/p/small/1")
    assert "/ga.js" not in seo.text and "script-src" not in seo.headers["content-security-policy"]


def test_on_with_valid_id(monkeypatch):
    monkeypatch.setenv("GA_MEASUREMENT_ID", "G-ABC123XYZ9")
    r = _home()
    assert 'data-ga="G-ABC123XYZ9"' in r.text
    csp = r.headers["content-security-policy"]
    assert "https://www.googletagmanager.com" in csp and "https://*.google-analytics.com" in csp
    seo = C.get("/p/small/1")
    assert '<script src="/ga.js" data-ga="G-ABC123XYZ9" async></script>' in seo.text and "停用外掛" in seo.text
    assert "script-src 'self' https://www.googletagmanager.com" in seo.headers["content-security-policy"]
    js = C.get("/ga.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"] and "googletagmanager" in js.text


def test_invalid_id_ignored(monkeypatch):
    monkeypatch.setenv("GA_MEASUREMENT_ID", '"><script>alert(1)</script>')
    r = _home()
    assert "<script>alert" not in r.text and 'data-ga=""' in r.text
    assert "googletagmanager" not in r.headers["content-security-policy"]
