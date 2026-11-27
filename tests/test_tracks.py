"""百岳軌跡：建置演算法、資料檔、GPX 下載端點。"""

import importlib.util
import json
import xml.etree.ElementTree as ET
from importlib.resources import files
from pathlib import Path

import pytest
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_tracks", ROOT / "scripts" / "build_tracks.py")
bt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bt)


# ---- 演算法

def test_haversine_one_km_north():
    # 緯度差 1/111.2 度約 1 公里
    assert abs(bt.hav((23.0, 121.0), (23.0 + 1 / 111.195, 121.0)) - 1000) < 5


def test_stitch_reverses_and_splits():
    a = [(23.0, 121.0), (23.001, 121.0)]
    b = [(23.002, 121.0), (23.001, 121.0)]           # 方向相反，應該反轉後接上
    far = [(23.5, 121.5), (23.501, 121.5)]           # 太遠，應該斷成新的一段
    segs = bt.stitch([a, b, far])
    assert len(segs) == 2
    assert segs[0] == [(23.0, 121.0), (23.001, 121.0), (23.002, 121.0)]


def test_resample_spacing():
    seg = [(23.0, 121.0), (23.0 + 1 / 111.195, 121.0)]  # 1 km
    pts = bt.resample(seg, 100)
    assert 10 <= len(pts) <= 12
    assert pts[0] == seg[0] and pts[-1] == seg[-1]


def test_climb_ignores_noise_and_counts_real_gain():
    flat_noise = [3000, 3002, 2999, 3001, 3000, 3003, 3000]
    assert bt.climb(flat_noise) == (0.0, 0.0)
    # 接近真實取樣：每點高差 10 m，上升 1000 m 再下降 500 m；中位數濾波只會在頂點與端點少算一格
    profile = [2000 + 10 * i for i in range(101)] + [3000 - 10 * i for i in range(1, 51)]
    up, down = bt.climb(profile)
    assert abs(up - 1000) <= 25 and abs(down - 500) <= 25
    assert bt.climb([None, 3000, None]) == (0.0, 0.0)
    # 懸崖邊單點跳動（雜訊）要濾掉；連續兩點以上的真實下凹要算進下降，不能變成 0
    spike = [2000, 2010, 2020, 1980, 2040, 2050, 2060]
    assert bt.climb(spike)[1] == 0
    dip = [2000, 2010, 2020, 2000, 1995, 2030, 2040, 2050]
    assert bt.climb(dip)[1] > 0   # 真實下凹會保留（中位數會稍微壓縮深度）


# ---- 資料檔（scripts/build_tracks.py 的產出）

def _meta():
    p = files("hiking_mcp").joinpath("data/tracks.json")
    if not p.is_file():
        pytest.skip("還沒執行 scripts/build_tracks.py")
    return json.loads(p.read_text(encoding="utf-8"))


def test_tracks_json_is_consistent_and_gpx_valid():
    meta = _meta()
    assert "OpenStreetMap" in meta["source"]
    peaks = {x["name"] for x in json.loads(files("hiking_mcp").joinpath("data/baiyue.json").read_text(encoding="utf-8"))}
    assert meta["tracks"]
    for slug, t in meta["tracks"].items():
        assert t["file"] == f"{slug}.gpx"
        assert t["distance_km"] > 0 and t["ascent_m"] >= 0 and t["descent_m"] >= 0
        assert set(t["peaks"]) <= peaks and t["peaks"]
        gpx = files("hiking_mcp").joinpath(f"data/tracks/{t['file']}")
        root = ET.fromstring(gpx.read_bytes())
        ns = {"g": "http://www.topografix.com/GPX/1/1"}
        assert root.findall(".//g:trkpt", ns)
        assert {w.findtext("g:name", namespaces=ns) for w in root.findall("g:wpt", ns)} == set(t["peaks"])
        assert "OpenStreetMap" in ET.tostring(root, encoding="unicode")


def test_peak_tracks_sorted_by_distance():
    _meta()
    from hiking_mcp.baiyue import load_tracks, peak_tracks

    meta = load_tracks()
    some_peak = next(iter(meta["tracks"].values()))["peaks"][0]
    hits = peak_tracks(some_peak, meta)
    assert hits and [h["distance_km"] for h in hits] == sorted(h["distance_km"] for h in hits)


# ---- 下載端點

@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("HIKING_NO_WATCH_LOOP", "1")
    from hiking_mcp import web
    with TestClient(web.app) as c:
        yield c


@pytest.mark.parametrize("name", ["..%2F..%2Fpyproject.toml", "osm-1.txt", "osm-abc.gpx", "x.gpx", "osm-1.gpx.exe"])
def test_gpx_endpoint_rejects_bad_names(client, name):
    assert client.get(f"/tracks/{name}").status_code == 404


def test_gpx_endpoint_serves_file(client):
    meta = _meta()
    f = next(iter(meta["tracks"].values()))["file"]
    r = client.get(f"/tracks/{f}")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/gpx+xml")
    assert "attachment" in r.headers["content-disposition"]
    assert r.text.startswith("<?xml")
