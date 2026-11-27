"""全台中級山（海拔 1,000～2,999 公尺的具名山頭）與登頂路線（離線建置）。

結果存進 src/hiking_mcp/data/mid_peaks.json 與 tracks/mid-*.gpx。

- 山頭：OpenStreetMap natural=peak，有名稱、標高 1,000～2,999 公尺；排除小百岳（同名且 3 公里內）、
  無意義的名稱，同名 500 公尺內只留一座。
- 縣市：OSM 縣市行政界（與冰品豆花相同的點在多邊形內判斷）。
- 路線：與小百岳相同，從山頂沿 OSM 可步行的路段找「可開車抵達的道路」，最多 2 條（登山口不同、路線差異夠大）。
  路網半徑 3.5 公里；找不到就標示「OSM 上沒有連到車道的路」（中級山常見：路跡不明或需探勘）。
- 海拔：內政部 20 m DEM（osmhacktw terrain-rgb 圖磚），缺圖磚時用 SRTM／Copernicus；爬升用 3 點中位數＋3 公尺門檻。

資料：© OpenStreetMap contributors（ODbL）；內政部 20 m DEM（政府資料開放授權）。
執行：.venv\\Scripts\\python.exe scripts\\build_mid_peaks.py
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent


def _mod(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


st = _mod("build_small_tracks")
ce = _mod("build_climb_ensemble")
ds = _mod("build_desserts")
bt = st.bt
DATA, TRACKS = bt.DATA, bt.TRACKS
BBOX = "(21.8,119.9,25.4,122.1)"   # 本島（中級山不在離島）
MIN_ELE, MAX_ELE = 1000, 3000
st.RADIUS_M = 3500
st.MAX_ROUTE_M = 15000
BATCH = 6
MAX_ROUTES = 2
BAD_NAME = re.compile(r"(^[\d\s.\-#]+$|三角點|基點|無名|山頂$|^Peak|^Mt\.?$|未命名|測站|雷達|基地台)", re.I)


WORKERS = 3
MIRRORS = ["https://overpass-api.de/api/interpreter", "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
           "https://overpass.private.coffee/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]


def fetch_ways(points: list[tuple[float, float]], start: int) -> bool:
    """平行用：查詢字串與 st.fetch_ways 完全相同，所以結果會寫進同一個快取檔。失敗就留給後面的循序步驟重試。"""
    import hashlib
    import httpx
    parts = "".join(f'way(around:{st.RADIUS_M},{la},{lo})["highway"];' for la, lo in points)
    query = f"[out:json][timeout:120];({parts});out geom;"
    st.CACHE_DIR.mkdir(exist_ok=True)
    f = st.CACHE_DIR / (hashlib.sha256(query.encode()).hexdigest()[:24] + ".json")
    if f.exists():
        return True
    for attempt in range(6):
        url = MIRRORS[(start + attempt) % len(MIRRORS)]
        try:
            r = httpx.post(url, data={"data": query}, headers=bt.UA, timeout=150)
            # 逾時的查詢也可能回 200，但結尾會有 "remark": "runtime error…"，那是不完整的資料
            if r.status_code == 200 and r.text.lstrip().startswith("{") and "runtime error" not in r.text[-600:]:
                f.write_text(r.text, encoding="utf-8")
                return True
        except Exception:  # noqa: BLE001 逾時、連線錯誤都換下一個鏡像站
            pass
        time.sleep(5)
    return False


def ele_of(tags: dict) -> float | None:
    m = re.match(r"\s*([\d.]+)", str(tags.get("ele", "")))
    try:
        return float(m.group(1)) if m else None
    except ValueError:
        return None


def pick_peaks() -> list[dict]:
    raw = st.overpass_strict(f'[out:json][timeout:170];node["natural"="peak"]["name"]{BBOX};out;', deadline=170)
    small = json.loads((DATA / "small_tracks.json").read_text(encoding="utf-8"))["peaks"]
    small100 = {p["no"]: p for p in json.loads((DATA / "small100.json").read_text(encoding="utf-8"))["peaks"]}
    small_pts = []
    for no, t in small.items():
        if "lat" in t:
            p = small100.get(int(no), {})
            names = {p.get("name", "")} | {a for a in p.get("alias", "").split("、") if a}
            small_pts.append((names, (t["lat"], t["lon"])))
    out: list[dict] = []
    for e in raw["elements"]:
        tags = e.get("tags", {})
        name = re.sub(r"[\x00-\x1f\x7f]", "", tags.get("name", "")).strip()[:30]
        z = ele_of(tags)
        if not name or z is None or not (MIN_ELE <= z < MAX_ELE) or BAD_NAME.search(name):
            continue
        pt = (e["lat"], e["lon"])
        if any(name in names and bt.hav(pt, sp) < 3000 for names, sp in small_pts):
            continue
        if any(x["name"] == name and bt.hav(pt, (x["lat"], x["lon"])) < 500 for x in out):
            continue
        alias = re.sub(r"[\x00-\x1f\x7f]", "", tags.get("alt_name", "") or tags.get("old_name", "")).strip()[:40]
        out.append({"id": e["id"], "name": name, "alias": alias.replace(";", "、"), "ele": round(z), "lat": e["lat"], "lon": e["lon"],
                    "name_en": re.sub(r"[\x00-\x1f\x7f]", "", tags.get("name:en", "")).strip()[:40]})
    return out


def dem(points: list[tuple[float, float]]) -> list[float | None]:
    vals = [ce.moi_ele(la, lo) for la, lo in points]
    if sum(v is None for v in vals) > len(vals) // 10:   # 圖磚缺太多：整條改用 SRTM／Copernicus
        return bt.elevations(points)
    return vals


def build_routes(p: dict, ways: list[dict]) -> list[dict]:
    found = st.routes_to_roads(p["lat"], p["lon"], ways, k=MAX_ROUTES)
    routes = []
    for i, r in enumerate(found, 1):
        pts = r["pts"]
        dist = sum(bt.hav(a, b) for a, b in zip(pts, pts[1:]))
        if dist < 100:   # 車道直接到山頂：沒有可走的步道，不算一條路線
            continue
        rs = bt.resample(pts, bt.SAMPLE_M) if len(pts) > 1 else pts
        elev = dem(rs)
        up, down = bt.climb(elev)
        vals = [z for z in elev if z is not None]
        fname = f"mid-{p['id']}.gpx" if i == 1 else f"mid-{p['id']}-{i}.gpx"
        label = r["trail"] or (f"由{r['road']}" if r["road"] else f"路線 {i}")
        bt.write_gpx(TRACKS / fname, f"中級山 {p['name']}：{label}", [[(la, lo, z) for (la, lo), z in zip(rs, elev)]],
                     [{"name": p["name"], "lat": p["lat"], "lon": p["lon"], "ele": p["ele"]},
                      {"name": f"登山口（{r['road'] or '車道'}）", "lat": pts[0][0], "lon": pts[0][1]}], p["id"], "node")
        routes.append({
            "file": fname, "label": label, "trail_name": r["trail"], "road_name": r["road"],
            "distance_km": round(dist / 1000, 2), "ascent_m": round(up), "descent_m": round(down),
            "max_ele_m": round(max(vals)) if vals else None, "start_ele_m": round(vals[0]) if vals else None,
            "trailhead": {"lat": round(pts[0][0], 6), "lon": round(pts[0][1], 6)},
            "road_to_summit": r["kind"] == "summit-road" or dist < 150,
        })
    return routes


def main() -> None:
    print("1/4 山頭（OSM）")
    peaks = pick_peaks()
    print(f"  {len(peaks)} 座")
    print("2/4 縣市")
    polys = ds.county_polys()
    for p in peaks:
        p["county"] = next((n for n, segs, bb in polys if bb[0] <= p["lon"] <= bb[2] and bb[1] <= p["lat"] <= bb[3]
                            and ds.inside(p["lon"], p["lat"], segs)), "")
    peaks = [p for p in peaks if p["county"]]
    # 依位置排序再分批：同一批的山靠在一起，Overpass 查到的路網重疊多、資料少
    peaks.sort(key=lambda p: (round(p["lat"] / 0.1), p["lon"]))
    print("3/4 路網與登頂路線")
    TRACKS.mkdir(parents=True, exist_ok=True)
    for old in TRACKS.glob("mid-*.gpx"):
        old.unlink()
    t0 = time.time()
    batches = [peaks[i:i + BATCH] for i in range(0, len(peaks), BATCH)]
    # 先平行下載路網（3 條執行緒，各自從不同鏡像站開始；結果寫進同一個快取），再依序計算路線
    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(fetch_ways, [(p["lat"], p["lon"]) for p in g], k % WORKERS): k for k, g in enumerate(batches)}
        for n, f in enumerate(cf.as_completed(futs), 1):
            if n % 10 == 0:
                print(f"  路網 {n}/{len(batches)}（{(time.time() - t0) / 60:.0f} 分）", flush=True)
    for k, group in enumerate(batches):
        i = k * BATCH
        try:
            ways = st.fetch_ways([(p["lat"], p["lon"]) for p in group])   # 已在快取裡
        except RuntimeError as e:
            print(f"  批次 {i}: {e}")
            ways = []
        for p in group:
            p["routes"] = build_routes(p, ways) if ways else []
        done = i + len(group)
        print(f"  {done}/{len(peaks)}（{(time.time() - t0) / 60:.0f} 分）" +
              "；".join(f"{p['name']} {len(p['routes'])} 條" for p in group), flush=True)
    print("4/4 存檔")
    peaks.sort(key=lambda p: (-p["ele"], p["name"]))
    meta = {
        "source": "山頭、縣市界與路網：© OpenStreetMap contributors（ODbL）；海拔：內政部 20 m DEM（osmhacktw terrain-rgb 圖磚），缺漏處用 SRTM 30 m／Copernicus 90 m",
        "note": "中級山指海拔 1,000～2,999 公尺的具名山頭（OSM 上有標高者），不含小百岳與百岳。路線由 OSM 路網自動算出：從可開車抵達的道路走到山頂的"
                "最短步行路徑（單程，最多 2 條），不一定是最常走的一條；中級山路跡常不明顯、需要讀圖與探勘經驗，請搭配正式地圖與最新記錄。",
        "built_at": time.strftime("%Y-%m-%d"),
        "peaks": peaks,
    }
    (DATA / "mid_peaks.json").write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    n = sum(1 for p in peaks if p["routes"])
    print(f"完成：{len(peaks)} 座，有路線 {n} 座，共 {sum(len(p['routes']) for p in peaks)} 條")


if __name__ == "__main__":
    main()
