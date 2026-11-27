"""小百岳與林業署步道（離線資料，不連網）。"""

import importlib.util
from pathlib import Path

from starlette.testclient import TestClient

from hiking_mcp import extras, server, web

ROOT = Path(__file__).resolve().parents[1]


def _build_module():
    spec = importlib.util.spec_from_file_location("build_extra", ROOT / "scripts" / "build_extra.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_small100_complete_and_clean():
    peaks = extras.small100()["peaks"]
    assert [p["no"] for p in peaks] == list(range(1, 101))
    by_no = {p["no"]: p for p in peaks}
    assert by_no[1]["name"] == "大屯山" and by_no[1]["height_m"] == 1092
    assert by_no[72]["name"] == "旗尾山"            # 這列原本被 ref 吃掉
    assert by_no[27]["name"] == "中坑山"            # 刪除線的舊名「飛鳳山」不算
    assert "王爺坑山" in by_no[27]["alias"]
    assert by_no[100]["name"] == "蛇頭山"
    for p in peaks:
        assert p["name"] and "、" not in p["name"] and "[[" not in p["name"] and "{{" not in p["note"]
        assert isinstance(p["height_m"], int) and 0 < p["height_m"] < 4000


def test_forest_trails_fields_and_coordinates():
    trails = extras.forest_trails()["trails"]
    assert len(trails) >= 100
    assert len({t["id"] for t in trails}) == len(trails)
    with_entry = [t for t in trails if t["entrances"]]
    assert len(with_entry) >= 100
    for t in with_entry:
        for e in t["entrances"]:
            assert 21.5 < e["lat"] < 26.5 and 119 < e["lon"] < 122.5
            assert e["map_url"].startswith("https://www.google.com/maps/search/?api=1&query=")
    assert all(str(t["difficulty"]) in {"1", "2", "3", "4", "5", "6", ""} for t in trails)


def test_twd97_conversion_known_point():
    # TWD97 TM2 原點：(250000, 0) 在中央經線 121°E 赤道上
    mod = _build_module()
    lat, lon = mod.twd97_to_wgs84(250000, 0)
    assert abs(lat) < 1e-6 and abs(lon - 121) < 1e-6
    # 用另一套正算公式（Snyder TM）把經緯度投影成 TWD97，再反算回來，誤差要在約 1 公尺內
    import math
    a, f, k0 = 6378137.0, 1 / 298.257222101, 0.9999
    e2 = f * (2 - f)
    ep2 = e2 / (1 - e2)

    def forward(lat_d, lon_d):
        phi, lam = math.radians(lat_d), math.radians(lon_d - 121)
        n = a / math.sqrt(1 - e2 * math.sin(phi) ** 2)
        t, c, A = math.tan(phi) ** 2, ep2 * math.cos(phi) ** 2, lam * math.cos(phi)
        m = a * ((1 - e2 / 4 - 3 * e2**2 / 64 - 5 * e2**3 / 256) * phi
                 - (3 * e2 / 8 + 3 * e2**2 / 32 + 45 * e2**3 / 1024) * math.sin(2 * phi)
                 + (15 * e2**2 / 256 + 45 * e2**3 / 1024) * math.sin(4 * phi) - (35 * e2**3 / 3072) * math.sin(6 * phi))
        x = 250000 + k0 * n * (A + (1 - t + c) * A**3 / 6 + (5 - 18 * t + t**2 + 72 * c - 58 * ep2) * A**5 / 120)
        y = k0 * (m + n * math.tan(phi) * (A**2 / 2 + (5 - t + 9 * c + 4 * c**2) * A**4 / 24
                                           + (61 - 58 * t + t**2 + 600 * c - 330 * ep2) * A**6 / 720))
        return x, y

    for lat0, lon0 in [(25.0340, 121.5645), (23.4700, 120.9573), (22.0, 120.75), (23.57, 119.58)]:
        lat, lon = mod.twd97_to_wgs84(*forward(lat0, lon0))
        assert abs(lat - lat0) < 1e-5 and abs(lon - lon0) < 1e-5, (lat0, lon0, lat, lon)


def test_biji_links_only_point_to_search():
    for p in extras.small100()["peaks"][:5]:
        assert p["biji_url"].startswith("https://hiking.biji.co/index.php?q=search&qStr=")
    t = extras.forest_trails()["trails"][0]
    assert t["biji_url"].startswith(extras.BIJI_SEARCH)


def test_search_filters():
    assert [p["name"] for p in extras.search_small("鳶山")] == ["鳶山"]
    assert any(p["name"] == "大屯山" for p in extras.search_small(county="台北"))  # 台／臺都能查
    assert any(p["name"] == "大屯山" for p in extras.search_small(county="臺北"))
    easy = extras.search_trails(max_level=2)
    assert easy and all(int(t["difficulty"]) <= 2 for t in easy)
    nat = extras.search_trails(national_only=True)
    assert nat and all(t["national"] for t in nat)
    assert extras.search_trails("加里山")


def test_mcp_tools():
    r = server.search_small_baiyue(keyword="大屯山")
    assert r["total_matches"] == 1 and r["peaks"][0]["no"] == 1
    r = server.search_popular_trails(county="宜蘭", max_level=3, limit=3)
    assert r["total_matches"] >= 1 and len(r["trails"]) <= 3 and "levels" in r


def test_api_extras_is_cacheable(monkeypatch, tmp_path):
    monkeypatch.setenv("HIKING_DATA_DIR", str(tmp_path))
    with TestClient(web.app) as c:
        r = c.get("/api/extras")
    assert r.status_code == 200
    j = r.json()
    assert len(j["small100"]) == 100 and len(j["trails"]) >= 100
    assert r.headers["cache-control"] == "public, max-age=86400"   # 靜態資料可快取，不被 no-store 蓋掉
    assert r.headers["x-content-type-options"] == "nosniff"
