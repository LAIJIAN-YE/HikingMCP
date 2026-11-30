"""公開部署模式（HIKING_PUBLIC=1）：關掉全站共用的缺額通知，讀 PORT。"""

import importlib

from starlette.testclient import TestClient


def load_web(monkeypatch, public: bool):
    if public:
        monkeypatch.setenv("HIKING_PUBLIC", "1")
    else:
        monkeypatch.delenv("HIKING_PUBLIC", raising=False)
    monkeypatch.setenv("HIKING_NO_WATCH_LOOP", "1")
    monkeypatch.setenv("HIKING_PREFETCH", "0")  # 測試不連外部網站
    from hiking_mcp import web
    return importlib.reload(web)


def test_public_mode_disables_watches(monkeypatch):
    web = load_web(monkeypatch, public=True)
    with TestClient(web.app) as c:
        assert c.get("/healthz").json() == {"ok": True, "public": True}
        assert c.get("/api/watches").status_code == 404
        assert c.post("/api/watches", json={}).status_code in (404, 405)
        page = c.get("/")
        assert 'data-public="1"' in page.text
        assert page.headers["strict-transport-security"] == "max-age=31536000"


def test_local_mode_keeps_watches(monkeypatch, tmp_path):
    monkeypatch.setenv("HIKING_WATCH_FILE", str(tmp_path / "w.json"))
    web = load_web(monkeypatch, public=False)
    with TestClient(web.app) as c:
        assert c.get("/healthz").json()["public"] is False
        assert c.get("/api/watches").status_code == 200
        page = c.get("/")
        assert 'data-public="0"' in page.text
        assert "strict-transport-security" not in page.headers  # 本機是 http，不加 HSTS


def test_main_reads_port_env(monkeypatch):
    web = load_web(monkeypatch, public=False)
    seen = {}
    monkeypatch.setenv("PORT", "10000")
    monkeypatch.setattr("sys.argv", ["hiking-web"])
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda app, host, port, log_level: seen.update(host=host, port=port))
    web.main()
    assert seen == {"host": "0.0.0.0", "port": 10000}
