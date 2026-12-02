"""匿名個人代碼：格式、存檔方式、API（頻率限制、互相隔離）。不連網。"""

import hashlib
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from hiking_mcp import parsers as p
from hiking_mcp import progress, web
from hiking_mcp.baiyue import plan_peaks

FX = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("HIKING_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("HIKING_PROGRESS_FILE", raising=False)
    return tmp_path


@pytest.fixture
def client(monkeypatch):
    routes = p.parse_routes((FX / "open_all.html").read_text(encoding="utf-8"))
    plans = plan_peaks(routes, {})

    async def fake_baiyue():
        return plans

    monkeypatch.setattr(web._shared, "baiyue", fake_baiyue)
    monkeypatch.setenv("HIKING_NO_WATCH_LOOP", "1")
    web.LIMITS = web.RateLimiter()  # 每個測試重新計數
    with TestClient(web.app) as c:
        yield c


def test_code_format_and_normalize():
    code = progress.new_code()
    assert len(code) == 14 and code[4] == code[9] == "-"
    assert not set(code.replace("-", "")) & set("01OIL")
    assert progress.normalize_code(code.lower().replace("-", " ")) == code
    for bad in ("", "ABCD-EFGH", "0OIL-ABCD-EFGH", "ABCD-EFGH-JKMN-PQ"):
        with pytest.raises(ValueError):
            progress.normalize_code(bad)


def test_files_are_named_by_hash(data_dir):
    code = progress.create_user()
    path = progress.user_progress_path(code)
    assert path.exists()
    assert path.parent == data_dir / "users"
    assert path.stem == hashlib.sha256(code.encode()).hexdigest()
    assert code not in path.name  # 檔名看不出代碼
    assert progress.load_progress(path) == {}


def test_create_user_codes_are_unique():
    codes = {progress.create_user() for _ in range(30)}
    assert len(codes) == 30


def test_api_create_and_use_code(client):
    code = client.post("/api/users").json()["code"]
    h = {"X-Hike-Code": code}
    r = client.get("/api/progress", headers=h)
    assert r.status_code == 200 and r.json()["climbed"] == {}
    r = client.put("/api/progress", headers=h, json={"climbed": {"雪山": {"date": "2025-10-01"}}})
    assert r.status_code == 200 and r.json()["summary"]["done"] == 1
    # 小寫、沒有破折號也可以
    r = client.get("/api/progress", headers={"X-Hike-Code": code.replace("-", "").lower()})
    assert r.json()["climbed"] == {"雪山": {"date": "2025-10-01"}}


def test_api_users_are_isolated(client):
    a = client.post("/api/users").json()["code"]
    b = client.post("/api/users").json()["code"]
    client.put("/api/progress", headers={"X-Hike-Code": a}, json={"climbed": {"玉山": {}}})
    assert client.get("/api/progress", headers={"X-Hike-Code": b}).json()["climbed"] == {}
    assert "玉山" in client.get("/api/progress", headers={"X-Hike-Code": a}).json()["climbed"]


def test_api_rejects_missing_bad_and_unknown_codes(client):
    assert client.get("/api/progress").status_code == 401
    assert client.get("/api/progress", headers={"X-Hike-Code": "nope"}).status_code == 400
    r = client.get("/api/progress", headers={"X-Hike-Code": "AAAA-BBBB-CCCC"})
    assert r.status_code == 404 and "找不到" in r.json()["error"]


def test_api_limits_guessing(client):
    statuses = [client.get("/api/progress", headers={"X-Hike-Code": "AAAA-BBBB-CCCC"}).status_code for _ in range(25)]
    assert statuses[:20] == [404] * 20
    assert set(statuses[20:]) == {429}


def test_api_limits_code_creation(client):
    statuses = [client.post("/api/users").status_code for _ in range(7)]
    assert statuses == [200] * 5 + [429] * 2


def test_api_does_not_accept_code_in_query(client):
    code = client.post("/api/users").json()["code"]
    assert client.get(f"/api/progress?code={code}").status_code == 401


def test_small100_progress_saved_with_same_code(client):
    code = client.post("/api/users").json()["code"]
    h = {"X-Hike-Code": code}
    j = client.put("/api/progress", headers=h, json={"small": {"1": {"date": "2026-11-01"}, "72": {"date": ""}}}).json()
    assert j["small"] == {"1": {"date": "2026-11-01"}, "72": {"date": ""}} and j["climbed"] == {}
    # 只送百岳時，小百岳保留
    j = client.put("/api/progress", headers=h, json={"climbed": {"玉山": {"date": ""}}}).json()
    assert "玉山" in j["climbed"] and set(j["small"]) == {"1", "72"}
    # 只送小百岳時，百岳保留
    j = client.put("/api/progress", headers=h, json={"small": {}}).json()
    assert "玉山" in j["climbed"] and j["small"] == {}
    assert client.get("/api/progress", headers=h).json()["small"] == {}
    # 驗證：編號要 1～100、日期格式
    for bad in ({"101": {}}, {"0": {}}, {"01": {}}, {"x": {}}, {"5": {"date": "2026/1/1"}}, {"5": "yes"}):
        r = client.put("/api/progress", headers=h, json={"small": bad})
        assert r.status_code == 400, bad
    assert client.put("/api/progress", headers=h, json={"small": ["1"]}).status_code == 400


def test_restore_from_browser_backup_after_server_wipe(client, data_dir):
    code = client.post("/api/users").json()["code"]
    h = {"X-Hike-Code": code}
    client.put("/api/progress", headers=h, json={"climbed": {"玉山": {"date": "2026-01-02"}}, "small": {"1": {}}})
    progress.user_progress_path(code).unlink()   # 模擬免費方案重啟後資料不見
    # 沒帶還原標頭：還是 404，不會自動建檔
    assert client.put("/api/progress", headers=h, json={"climbed": {}}).status_code == 404
    assert not progress.user_progress_path(code).exists()
    r = client.put("/api/progress", headers={**h, "X-Hike-Restore": "1"},
                   json={"climbed": {"玉山": {"date": "2026-01-02"}}, "small": {"1": {}}})
    assert r.status_code == 200 and "玉山" in r.json()["climbed"] and set(r.json()["small"]) == {"1"}
    assert "玉山" in client.get("/api/progress", headers=h).json()["climbed"]


def test_restore_header_does_not_overwrite_existing_or_work_on_get(client):
    code = client.post("/api/users").json()["code"]
    h = {"X-Hike-Code": code}
    client.put("/api/progress", headers=h, json={"climbed": {"玉山": {}}})
    # 已存在時，還原標頭只是一般存檔
    r = client.put("/api/progress", headers={**h, "X-Hike-Restore": "1"}, json={"small": {"2": {}}})
    assert "玉山" in r.json()["climbed"]
    # GET 帶還原標頭不會建檔
    r = client.get("/api/progress", headers={"X-Hike-Code": "AAAA-BBBB-CCCC", "X-Hike-Restore": "1"})
    assert r.status_code == 404


def test_restore_with_bad_body_leaves_no_file(client):
    h = {"X-Hike-Code": "AAAA-BBBB-CCCC", "X-Hike-Restore": "1"}
    assert client.put("/api/progress", headers=h, json={"climbed": ["玉山"]}).status_code == 400
    assert client.put("/api/progress", headers=h, content=b"[" * 5000).status_code == 400   # 太深的巢狀
    assert client.put("/api/progress", headers=h, content=b"x" * 20000).status_code == 413
    assert not progress.user_progress_path("AAAA-BBBB-CCCC").exists()
    assert not list(progress.user_progress_path("AAAA-BBBB-CCCC").parent.glob("*.tmp"))


def test_restore_shares_creation_limit(client):
    statuses = []
    for i in range(7):
        code = progress.normalize_code(f"AAAA-BBBB-CC{'CDEFGH'[i % 6]}{'CDEFGH'[i // 6]}")
        statuses.append(client.put("/api/progress", headers={"X-Hike-Code": code, "X-Hike-Restore": "1"},
                                   json={"climbed": {}}).status_code)
    assert statuses == [200] * 5 + [429] * 2


def test_dates_must_be_real_ascii_dates(client):
    code = client.post("/api/users").json()["code"]
    h = {"X-Hike-Code": code}
    for bad in ("2024-01-01\n", "٢٠٢٤-٠١-٠١", "9999-99-99", "2024-02-30"):
        assert client.put("/api/progress", headers=h, json={"small": {"3": {"date": bad}}}).status_code == 400, repr(bad)
        assert client.put("/api/progress", headers=h, json={"climbed": {"玉山": {"date": bad}}}).status_code == 400, repr(bad)
    assert client.put("/api/progress", headers=h, json={"small": {"3": {"date": "2024-02-29"}}}).status_code == 200
