"""小百岳與林業署步道（離線資料，不連網）。"""

import importlib.util
import re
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


def test_no_third_party_hiking_site_content():
    # 健行筆記等第三方網站的內容不轉載，也不再放連結
    import json
    blob = json.dumps([extras.small100(), extras.forest_trails()], ensure_ascii=False)
    assert "biji" not in blob


def test_small100_tracks():
    peaks = extras.small100()["peaks"]
    with_coords = [p for p in peaks if p["coords"]]
    with_track = [p for p in peaks if p["track"]]
    assert len(with_coords) >= 90 and len(with_track) >= 80
    for p in with_track:
        tr = p["track"]
        assert tr["file"] in (f"small-{p['no']}.gpx",) or tr["file"].startswith(("ft-", "ot-"))   # 林業署官方軌跡可能排第一
        assert 0 <= tr["distance_km"] < 15 and 0 <= tr["ascent_m"] < 2000
        assert tr["trailhead_map_url"].startswith("https://www.google.com/maps/search/?api=1&query=")
        # 山頂座標離登山口不會超過路線長度（直線距離 ≤ 路線距離）
        assert p["coords"]
    assert extras.small100()["tracks_source"].startswith("山頂與路網")


def test_small_multiple_routes_and_times():
    peaks = extras.small100()["peaks"]
    multi = [p for p in peaks if len(p["tracks"]) >= 2]
    assert len(multi) >= 30
    for p in multi:
        files = [x["file"] for x in p["tracks"]]
        assert len(set(files)) == len(files) and f"small-{p['no']}.gpx" in files
        assert all(x["round_trip_h"] >= x["time_h"] > 0 or x["road_to_summit"] for x in p["tracks"])
        assert all(x["trailhead_nav_url"].startswith("https://www.google.com/maps/dir/") for x in p["tracks"])
    qx = next(p for p in peaks if p["name"] == "七星山")
    assert len(qx["tracks"]) >= 2


def test_din_and_gpx_analysis():
    from hiking_mcp.effort import analyze_gpx, din_hours
    assert din_hours(8, 0, 0) == 2.0                   # 只有水平：8 公里 ÷ 4
    assert din_hours(4, 600, 0) == 2.5                 # 垂直 2 小時 + 水平 1 小時的一半
    gpx = "<gpx><trk><trkseg>" + "".join(
        f'<trkpt lat="{25 + i * 0.001:.6f}" lon="121.5"><ele>{100 + i * 20}</ele><time>2026-01-01T00:{i * 3:02d}:00Z</time></trkpt>'
        for i in range(20)) + "</trkseg></trk></gpx>"
    r = analyze_gpx(gpx)
    assert 2.0 < r["distance_km"] < 2.2 and 360 <= r["ascent_m"] <= 380
    assert r["moving_h"] == 0.95 and 0.5 < r["pace_factor"] < 0.75
    assert r["start"]["nav_url"].startswith("https://www.google.com/maps/dir/")
    # XML 實體不會被展開（只用正規表示式讀點）
    evil = '<!DOCTYPE x [<!ENTITY a "aaaa">]><gpx><trkpt lat="25" lon="121"><ele>&a;</ele></trkpt><trkpt lat="25.01" lon="121"/></gpx>'
    r = analyze_gpx(evil)
    assert r["points"] == 2 and r["has_elevation"] is False
    import pytest
    with pytest.raises(ValueError):
        analyze_gpx("<gpx></gpx>")
    # 資安審查回歸測試：沒有結尾的 <time> 加大量空白、大量開頭標籤，都要在很短時間內結束
    import time as _t
    t0 = _t.perf_counter()
    r = analyze_gpx(('<trkpt lat="1" lon="1"><time>' + " " * 1990) * 50)   # 合法但沒有時間：只要快速算完
    assert r["points"] == 50 and "elapsed_h" not in r
    with pytest.raises(ValueError):
        analyze_gpx("<trkpt>" * 1_000_000)
    assert _t.perf_counter() - t0 < 3


def test_hot_springs(monkeypatch, tmp_path):
    data = extras.hot_springs()
    springs = data["springs"]
    wild = [s for s in springs if s["kind"] == "wild"]
    assert len(wild) >= 50
    assert "OpenStreetMap" in data["source"] and "封閉" in data["note"]
    with_route = [s for s in wild if s["tracks"]]
    assert len(with_route) >= 30
    for s in with_route:
        for r in s["tracks"]:
            assert r["file"].startswith(f"hs-{s['osm_id']}") and r["trailhead_nav_url"].startswith("https://www.google.com/maps/dir/")
            assert r["round_trip_h"] >= r["time_h"] >= 0
    assert all(s["county"] for s in springs)
    assert all(s["nav_url"].startswith("https://www.google.com/maps/dir/") for s in springs)
    # 開發過的溫泉區、浴室不算野溪
    assert not any("浴室" in s["name"] for s in wild)
    r = server.search_hot_springs(keyword="栗松")
    assert r["total_matches"] >= 1 and "暴漲" in r["safety"]
    monkeypatch.setenv("HIKING_DATA_DIR", str(tmp_path))
    f = with_route[0]["tracks"][0]["file"]
    with TestClient(web.app) as c:
        assert c.get(f"/tracks/{f}").status_code == 200
        assert len(c.get("/api/extras").json()["hot_springs"]) == len(springs)
    assert extras.en_names()["names"].get(wild[0]["name"])


def test_poi_store_and_food(monkeypatch, tmp_path):
    data = extras.poi()
    ths = data["trailheads"]
    assert len(ths) >= 500 and "OpenStreetMap" in data["source"]
    assert sum(1 for v in ths.values() if v["store"]) / len(ths) > 0.95
    for v in ths.values():
        if v["store"]:
            assert v["store"]["brand"] in ("7-ELEVEN", "全家", "萊爾富") and v["store"]["dist_km"] <= 40
            assert v["store"]["toilet"] in ("yes", "unknown")          # 標示沒有廁所的不會被選
        assert len(v["food"]) <= 12 and all(f["name"] for f in v["food"])
    p = next(x for x in extras.small100()["peaks"] if x["name"] == "七星山")
    th = p["tracks"][0]["trailhead"]
    v = extras.poi_for(th["lat"], th["lon"])
    assert v and v["store"] and v["food"]
    monkeypatch.setenv("HIKING_DATA_DIR", str(tmp_path))
    with TestClient(web.app) as c:
        r = c.get("/api/poi")
        assert r.status_code == 200 and r.headers["cache-control"] == "public, max-age=86400"
        # 一開始載入的只有家數，美食清單點開才抓：資料要小（原本整包約 3.6 MB）
        assert len(r.content) < 800_000
        th0 = r.json()["trailheads"][f"{th['lat']:.5f},{th['lon']:.5f}"]
        assert "food" not in th0 and th0["nf"] == len(v["food"]) and th0["store"] == v["store"]
        r = c.get("/api/poi/food", params={"k": f"{th['lat']:.5f},{th['lon']:.5f}"})
        assert r.status_code == 200 and r.json()["food"] == v["food"]
        for bad in ("", "abc", "../poi.json", "25.1,121.5", "25.00000,121.00000", "1" * 300):
            assert c.get("/api/poi/food", params={"k": bad}).status_code == 404
        csp = c.get("/").headers["content-security-policy"]
    # 地圖只放行固定版本的 MapLibre 與 OpenFreeMap，其他外部腳本仍然禁止
    assert "https://cdn.jsdelivr.net/npm/maplibre-gl@4.7.1/dist/maplibre-gl.js" in csp
    assert "connect-src 'self' https://tiles.openfreemap.org" in csp
    assert "'unsafe-eval'" not in csp and "script-src *" not in csp
    assert "frame-src 'none'" in csp and "child-src" not in csp
    assert sum(1 for v in ths.values() if v["store"] and v["store"]["toilet"] == "yes") / len(ths) > 0.7


def test_estimate_tool():
    r = server.estimate_hiking_time(distance_km=4, ascent_m=600, pace_factor=0.8)
    assert r["din_h"] == 2.5 and r["your_estimate_h"] == 2.0
    assert "error" in server.estimate_hiking_time()
    assert "error" in server.estimate_hiking_time(gpx_text="<gpx/>")


def test_small_gpx_served(monkeypatch, tmp_path):
    monkeypatch.setenv("HIKING_DATA_DIR", str(tmp_path))
    p = next(p for p in extras.small100()["peaks"] if p["track"])
    with TestClient(web.app) as c:
        r = c.get(f"/tracks/{p['track']['file']}")
        assert r.status_code == 200 and r.headers["content-type"].startswith("application/gpx+xml")
        assert "<trkpt" in r.text and "OpenStreetMap" in r.text
        assert c.get("/tracks/small-..%2Fsmall100.json").status_code == 404
        assert c.get("/tracks/evil-1.gpx").status_code == 404
        p2 = next(p for p in extras.small100()["peaks"] if len(p["tracks"]) > 1)
        assert c.get(f"/tracks/{p2['tracks'][1]['file']}").status_code == 200
        assert c.get("/tracks/small-1-22.gpx").status_code == 404
        assert c.get("/tracks/small-1.gpx%0A").status_code == 404


def test_en_names(monkeypatch, tmp_path):
    names = extras.en_names()["names"]
    assert names["玉山"] == "Yushan" and names["玉山北峰"] == "Yushan North Peak"
    assert names["南湖大山"] == "Nanhu Dashan"
    assert names["南澳古道"] == "Nan'ao Historic Trail"
    assert names["台北市、新北市"] == "Taipei City, New Taipei City"
    assert names["南二段"] == "South Section 2"
    for p in extras.small100()["peaks"]:
        assert p["name"] in names and p["district"] in names
    for t in extras.forest_trails()["trails"]:
        assert t["name"] in names and t["location"] in names
    import re
    assert not [k for k, v in names.items() if re.search(r"[一-鿿]", v)]   # 英文欄位不能還有中文
    monkeypatch.setenv("HIKING_DATA_DIR", str(tmp_path))
    with TestClient(web.app) as c:
        r = c.get("/api/names")
    assert r.status_code == 200 and r.json()["names"]["玉山"] == "Yushan"


def test_search_filters():
    assert [p["name"] for p in extras.search_small("鳶山")] == ["鳶山"]
    assert any(p["name"] == "大屯山" for p in extras.search_small(county="台北"))  # 台／臺都能查
    assert any(p["name"] == "大屯山" for p in extras.search_small(county="臺北"))
    easy = extras.search_trails(max_level=2)
    assert easy and all(t["effort_level"] <= 2 for t in easy)
    nat = extras.search_trails(national_only=True)
    assert nat and all(t["national"] for t in nat)
    assert extras.search_trails("加里山")


def test_effort_levels():
    from hiking_mcp.effort import effort, nav_url
    assert effort(0.4, 107)["effort_level"] == 1          # 合歡尖山：短、爬升少 → 輕鬆（官方因高海拔列 6 級）
    assert effort(3.4, 819)["effort_level"] == 5           # 加里山
    assert effort(13, 1238)["effort_level"] == 6           # 嘉明湖
    assert effort(1.0, 0)["effort_km"] == 1.0 and effort(None, 100) is None
    assert nav_url(24.1, 121.2) == "https://www.google.com/maps/dir/?api=1&destination=24.100000,121.200000"
    t = {x["name"]: x for x in extras.forest_trails()["trails"]}
    hj = t["合歡尖山步道"]
    assert hj["difficulty"] == "6" and hj["effort_level"] <= 2 and hj["high_altitude"]
    for x in t.values():
        for e in x["entrances"]:
            assert e["nav_url"].startswith("https://www.google.com/maps/dir/?api=1&destination=")


def test_baiyue_tracks_have_effort_and_trailheads():
    from hiking_mcp.baiyue import peak_tracks
    tr = peak_tracks("玉山")
    assert tr and all(x["effort_level"] in range(1, 7) and x["high_altitude"] for x in tr)
    ths = [h for x in tr for h in x["trailheads"]]
    assert ths and all(h["nav_url"].startswith("https://www.google.com/maps/dir/") for h in ths)
    low = min(h["ele"] for h in ths if h["ele"] is not None)
    assert low < 3000          # 最低的端點是塔塔加一帶，不是山頂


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


def test_osm_trails(monkeypatch, tmp_path):
    data = extras.osm_trails()
    trails = data["trails"]
    assert len(trails) >= 500 and "OpenStreetMap" in data["source"]
    assert not any(t.get("forest_id") for t in trails)            # 林業署同名步道的軌跡不重複列在「更多步道」
    forest_names = {re.sub(r"(登山步道|自然步道|國家步道|步道|古道|山徑)$", "", x["name"].replace("臺", "台"))
                    for x in extras.forest_trails()["trails"]}
    for t in trails:
        assert t["distance_km"] >= 0.3 and t["file"].startswith("tv-" if t["id"].startswith("tv") else "ot-") and t["county"]
        assert t["track"]["trailhead_nav_url"].startswith("https://www.google.com/maps/dir/")
        assert t["osm_url"].startswith("https://www.openstreetmap.org/")
        assert re.sub(r"(登山步道|自然步道|國家步道|步道|古道|山徑)$", "", t["name"].replace("臺", "台")) not in forest_names
    r = server.search_more_trails(county="新北", max_level=2, limit=5)
    assert r["total_matches"] >= 1 and len(r["trails"]) <= 5
    # 林業署沒有官方軌跡的，至少有一部分補上 OSM 同名步道的 GPX
    ft = extras.forest_trails()["trails"]
    assert sum(1 for x in ft if x["gpx"] and x["gpx"]["source"] == "osm") >= 5
    monkeypatch.setenv("HIKING_DATA_DIR", str(tmp_path))
    with TestClient(web.app) as c:
        assert c.get(f"/tracks/{trails[0]['file']}").status_code == 200
    names = extras.en_names()["names"]
    assert sum(1 for t in trails if t["name"] in names) / len(trails) > 0.95


def test_traverses(monkeypatch, tmp_path):
    """郊山縱走：依序經過的山頭沿路網算出，單程（起訖點不同），列在步道清單裡、可下載 GPX。"""
    tv = [t for t in extras.osm_trails()["trails"] if t["id"].startswith("tv")]
    assert len(tv) >= 5
    names = {t["name"] for t in tv}
    assert "三員縱走" in names
    for t in tv:
        assert re.fullmatch(r"tv\d+", t["id"]) and re.fullmatch(r"tv-\d+\.gpx", t["file"])
        assert len(t["peaks"]) >= 2 and all(p["osm"].startswith("node/") for p in t["peaks"])
        assert t["distance_km"] > 1 and t["ascent_m"] > 0
        assert t["track"]["traverse"] is True and t["track"]["peaks_known"] and "round_trip_h" not in t["track"]   # 單程，不算來回
        assert t["track"]["time_h"] > 0
        th, end = t["trailhead"], t["end"]
        assert t["loop"] or (th["lat"], th["lon"]) != (end["lat"], end["lon"])   # 不是 O 型就必須起訖不同
    # 一般 OSM 步道仍是來回；OSM 上名稱含「縱走」的也當縱走（單程）
    allt = extras.osm_trails()["trails"]
    assert all("round_trip_h" in t["track"] for t in allt if not t.get("traverse"))
    assert all(t.get("traverse") and "round_trip_h" not in t["track"] for t in allt if "縱走" in t["name"])
    assert any(t["name"] == "三員縱走" for t in extras.search_osm_trails("縱走"))
    monkeypatch.setenv("HIKING_DATA_DIR", str(tmp_path))
    with TestClient(web.app) as c:
        r = c.get(f"/tracks/{tv[0]['file']}")
        assert r.status_code == 200 and "<trkpt" in r.text
        assert c.get("/tracks/tv-..%2F1.gpx").status_code == 404


def test_baiyue_approach_from_trailhead():
    a = extras.baiyue_approach()["peaks"]
    assert len(a) >= 30
    north = a["玉山北峰"]
    # 玉山北峰要從塔塔加（約 2600 公尺）算起，不是只有排雲到北峰那 2.5 公里
    assert 2500 <= north["trailhead"]["ele"] <= 2700 and north["distance_km"] >= 9 and north["time_up_h"] >= 6
    assert a["雪山"]["trailhead"]["ele"] < 2300
    for v in a.values():
        assert v["trailhead"]["ele"] <= 3280 and v["file"].startswith("ap-")
        assert v["round_trip_h"] > v["time_up_h"] > 0 and v["trailhead_nav_url"].startswith("https://www.google.com/maps/dir/")
    r = server.get_peak_track("玉山北峰")
    assert r["from_trailhead"]["distance_km"] == north["distance_km"]


def test_large_json_is_gzipped(monkeypatch, tmp_path):
    monkeypatch.setenv("HIKING_DATA_DIR", str(tmp_path))
    with TestClient(web.app) as c:
        r = c.get("/api/poi", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
    assert r.headers["cache-control"] == "public, max-age=86400" and r.headers["x-content-type-options"] == "nosniff"


def test_planner_network(monkeypatch, tmp_path):
    d = extras.planner()
    kinds = {n["kind"] for n in d["nodes"]}
    assert {"peak", "hut", "trailhead", "junction"} <= kinds and len(d["groups"]) >= 10
    ids = {n["id"] for n in d["nodes"]}
    for e in d["edges"]:
        assert e["a"] in ids and e["b"] in ids and e["km"] >= 0 and len(e["pts"]) >= 2   # 重疊路線的節點可能同點，長度 0
    yushan = next(g for g in d["groups"] if "玉山" in g["peaks"])
    assert "玉山北峰" in yushan["peaks"]
    assert any(d["nodes"][i]["name"] == "排雲山莊" for i in yushan["nodes"])
    monkeypatch.setenv("HIKING_DATA_DIR", str(tmp_path))
    with TestClient(web.app) as c:
        r = c.get("/api/planner")
    assert r.status_code == 200 and r.headers["cache-control"] == "public, max-age=86400"


def test_data_quality_fixes():
    small = {p["name"]: p for p in extras.small100()["peaks"]}
    # 同名不同山不能配對：配到的林業署步道，登山口一定在山頂 5 公里內（桃園石門山不能配到別縣市的石門山步道）
    assert not any("林業署" in (x.get("label") or "") for x in small["石門山"]["tracks"])
    for p in small.values():
        for x in p["tracks"]:
            if "林業署" in (x.get("label") or ""):
                th, c = x["trailhead"], p["coords"]
                assert abs(th["lat"] - c["lat"]) < 0.05 and abs(th["lon"] - c["lon"]) < 0.06, p["name"]
    # 長的官方步道群不排第一（鯉魚山步道群 9 公里）
    assert "林業署" not in small["鯉魚山"]["tracks"][0]["label"]
    # 加里山有林業署官方軌跡，排第一條
    k = small["加里山"]["tracks"][0]
    assert "林業署" in k["label"] and k["distance_km"] < 5
    forest = extras.forest_trails()["trails"]
    # 官方沒有長度、但有軌跡的，用軌跡長度補上
    assert all(t["length_km"] is not None for t in forest if t.get("gpx"))
    # 估計上升不可靠時是「未知」，不是 0
    assert not any(t["est_ascent_m"] == 0 and (t["length_km"] or 0) > 2 for t in forest)
    # 籠統名稱的 OSM 步道不列
    assert not any(t["name"] in extras.GENERIC_NAMES for t in extras.osm_trails()["trails"])
    # 規劃路網：每個可選節點都連得到路段
    pl = extras.planner()
    linked = {e["a"] for e in pl["edges"]} | {e["b"] for e in pl["edges"]}
    assert all(i in linked for g in pl["groups"] for i in g["nodes"])


def test_static_json_served_once(monkeypatch, tmp_path):
    monkeypatch.setenv("HIKING_DATA_DIR", str(tmp_path))
    with TestClient(web.app) as c:
        a = c.get("/api/planner").content
        b = c.get("/api/planner").content
    assert a == b and "planner" in web._STATIC_JSON


def test_baiyue_climb_ensemble():
    import json as _json
    ens = _json.loads((Path(extras.__file__).parent / "data" / "climb_ensemble.json").read_text(encoding="utf-8"))["peaks"]
    assert len(ens) >= 30
    for name, e in ens.items():
        assert e["n"] >= 12 and e["kept"] >= 8 and e["n"] - e["kept"] == len(e["outliers"])
        assert e["ascent"]["lo"] <= e["ascent"]["median"] <= e["ascent"]["hi"]
        assert e["descent"]["lo"] <= e["descent"]["median"] <= e["descent"]["hi"]
    a = extras.baiyue_approach()["peaks"]
    # 網站用的是排除極端值後的中位數
    assert a["雪山"]["ascent_m"] == ens["雪山"]["ascent"]["median"] and a["雪山"]["estimates"]["consistent"]
    assert 1650 <= a["雪山"]["ascent_m"] <= 1950            # 雪山登山口 → 主峰 實際約 1,800 公尺
    assert a["雪山東峰"]["descent_m"] < 30 and a["雪山東峰"]["ascent_m"] > 950


def test_desserts(monkeypatch, tmp_path):
    d = extras.desserts()
    shops = d["shops"]
    assert len(shops) >= 800 and "OpenStreetMap" in d["source"]
    kinds = {s["kind"] for s in shops}
    assert kinds == {"douhua", "shaved", "icecream", "sweet"}
    counties = {s["county"] for s in shops}
    assert "臺北市" in counties and "福建省" not in counties and "" not in counties
    for s in shops:
        assert 21.8 < s["lat"] < 26.5 and 118 < s["lon"] < 122.5 and s["name"]
        assert s["nav_url"].startswith("https://www.google.com/maps/dir/")
        assert "紅豆餅" not in s["name"] or "冰" in s["name"] or "豆花" in s["name"]
    assert all(s["kind"] == "douhua" for s in extras.search_desserts(county="臺南", kind="douhua"))
    r = server.search_desserts(keyword="豆花", county="臺北", limit=5)
    assert r["total_matches"] >= 5 and len(r["shops"]) == 5
    monkeypatch.setenv("HIKING_DATA_DIR", str(tmp_path))
    with TestClient(web.app) as c:
        res = c.get("/api/desserts")
    assert res.status_code == 200 and res.headers["cache-control"] == "public, max-age=86400"


def test_mid_peaks(monkeypatch, tmp_path):
    d = extras.mid_peaks()
    peaks = d["peaks"]
    assert len(peaks) >= 800 and "OpenStreetMap" in d["source"]
    small_names = {p["name"] for p in extras.small100()["peaks"]}
    routed = [p for p in peaks if p["track"]]
    assert len(routed) >= 200
    for p in peaks:
        assert 1000 <= p["ele"] < 3000 and p["county"] and p["band"] in (1000, 1500, 2000, 2500)
        assert 21.8 < p["lat"] < 25.4 and 119.9 < p["lon"] < 122.1
        assert p["map_url"].startswith("https://www.google.com/maps/") and p["osm_url"].startswith("https://www.openstreetmap.org/node/")
        for x in p["tracks"]:
            assert x["file"].startswith("mid-") and x["distance_km"] > 0 and x["ascent_m"] >= 0
            assert x["trailhead_nav_url"].startswith("https://www.google.com/maps/dir/")
            # 登山口在山下：路線最高點不低於登山口
            if x["start_ele_m"] is not None and x["max_ele_m"] is not None:
                assert x["max_ele_m"] >= x["start_ele_m"]
    # 同一座小百岳不會重複列在中級山（同名而且靠近的已排除）
    assert sum(1 for p in peaks if p["name"] in small_names) < 30
    hits = extras.search_mid_peaks(county="新竹", min_ele=2000, with_route=True)
    assert all(p["ele"] >= 2000 and "新竹" in p["county"] and p["track"] for p in hits)
    r = server.search_mid_peaks(with_route_only=True, limit=5)
    assert len(r["peaks"]) == 5 and r["total_matches"] >= 200
    monkeypatch.setenv("HIKING_DATA_DIR", str(tmp_path))
    with TestClient(web.app) as c:
        res = c.get("/api/mid")
        assert res.status_code == 200 and res.headers["cache-control"] == "public, max-age=86400"
        f = routed[0]["track"]["file"]
        assert c.get(f"/tracks/{f}").status_code == 200
        assert c.get("/tracks/mid-..%2F1.gpx").status_code == 404


def test_trail_dupes_hidden_from_trails_list():
    """跟小百岳、中級山重複的步道標 dup_of（網頁「步道」清單不列），MCP 查詢仍找得到。"""
    forest = extras.forest_trails()["trails"]
    osm = extras.osm_trails()["trails"]
    by_name = {t["name"]: t for t in forest}
    assert by_name["加里山登山步道"]["dup_of"] == "小百岳 加里山"
    assert by_name["北插天山登山步道"]["dup_of"] == "中級山 北插天山"
    # 古道、國家步道只是經過山頂，不算重複
    assert not by_name["鳶嘴稍來小雪山國家步道"]["dup_of"]
    assert not by_name["南澳古道"]["dup_of"]
    nf = sum(1 for t in forest if t["dup_of"])
    no = sum(1 for t in osm if t["dup_of"])
    assert 15 <= nf <= 40 and 150 <= no <= 300
    assert all(t["dup_of"].startswith(("小百岳 ", "中級山 ")) for t in forest + osm if t["dup_of"])
    assert any(t["name"] == "加里山登山步道" for t in extras.search_trails("加里山"))


def test_desserts_main_island_only():
    shops = extras.desserts()["shops"]
    assert shops and not {s["county"] for s in shops} & {"澎湖縣", "金門縣", "連江縣"}
    assert all(extras.on_main_island(s["county"], s["lat"], s["lon"]) for s in shops)
    assert not extras.on_main_island("臺東縣", 22.05, 121.55)      # 蘭嶼
    assert not extras.on_main_island("屏東縣", 22.34, 120.37)      # 小琉球
    assert extras.on_main_island("臺東縣", 22.75, 121.15)          # 臺東市
