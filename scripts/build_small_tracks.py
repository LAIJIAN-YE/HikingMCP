"""建置小百岳的登頂軌跡、距離、爬升與 GPX（離線執行，結果存進 src/hiking_mcp/data/）。

小百岳多半沒有 OSM「登山路線關係」，所以改用路網計算：
1. 山頂座標：OSM 的 natural=peak，名稱（或別名）相符，標高最接近者。
2. 路線：抓山頂 2.5 公里內的 OSM 道路與步道，從山頂沿可步行的路段找「最近可開車抵達的道路」的最短路徑，
   當作登山口 → 山頂的單程路線（不一定是最熱門的那條）。
3. 海拔：SRTM 30 m（OpenTopoData）；爬升計算與百岳相同（50 m 取樣、3 點平滑、5 m 門檻）。

資料：© OpenStreetMap contributors（ODbL）；SRTM 30 m（OpenTopoData）。
執行：.venv\\Scripts\\python.exe scripts\\build_small_tracks.py
"""

from __future__ import annotations

import heapq
import importlib.util
import json
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("build_tracks", HERE / "build_tracks.py")
bt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bt)

DATA, TRACKS = bt.DATA, bt.TRACKS
TAIWAN = "(21.8,118.0,26.5,122.2)"   # 含金門、馬祖、澎湖
RADIUS_M = 2000
SNAP_M = 300                          # 山頂離最近的路網節點超過這個距離就放棄
CAR = {"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential",
       "living_street", "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link"}
# service（山頂軍事／電信道路多半是這類，常有管制）算可步行，但不當登山口
WALK = CAR | {"service", "path", "footway", "steps", "track", "bridleway", "pedestrian", "cycleway", "road"}
NO_CAR = {"no", "private"}
BATCH = 4                             # 一次查幾座山的路網
bt.OVERPASS[:] = ["https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter",
                  "https://maps.mail.ru/osm/tools/overpass/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]


def pick_peaks(small: list[dict]) -> dict[int, dict]:
    names: dict[str, list[int]] = {}
    for p in small:
        for n in [p["name"], *[a for a in p["alias"].split("、") if a]]:
            names.setdefault(n, []).append(p["no"])
    rx = "|".join(sorted(names, key=len, reverse=True))
    raw = bt.overpass(f'[out:json][timeout:180];node["natural"="peak"]["name"~"^({rx})$"]{TAIWAN};out;')
    by_no = {p["no"]: p for p in small}
    cand: dict[int, list[tuple[float, dict]]] = {}
    for e in raw["elements"]:
        tags = e.get("tags", {})
        for no in names.get(tags.get("name", ""), []):
            h = by_no[no]["height_m"]
            try:
                ele = float(str(tags.get("ele", "")).replace("m", "").strip())
            except ValueError:
                ele = None
            diff = abs(ele - h) if ele is not None else 999
            cand.setdefault(no, []).append((diff, {"lat": e["lat"], "lon": e["lon"], "ele": ele, "osm": e["id"]}))
    out = {}
    for no, cs in cand.items():
        cs.sort(key=lambda x: x[0])
        diff, best = cs[0]
        # 有標高就要接近（同名山很多，例如觀音山）；沒標高只在唯一候選時採用
        if diff <= 80 or (diff == 999 and len(cs) == 1):
            out[no] = best
    return out


CACHE_DIR = HERE / ".osm_cache"


_GOOD = [0]


def overpass_strict(query: str, tries: int = 8, deadline: float = 75) -> dict:
    """Overpass 查詢：每次有總時限（避免伺服器慢慢吐資料卡住），輪流換鏡像站；結果存在本機快取。"""
    import concurrent.futures as cf
    import hashlib
    import httpx
    CACHE_DIR.mkdir(exist_ok=True)
    f = CACHE_DIR / (hashlib.sha256(query.encode()).hexdigest()[:24] + ".json")
    if f.exists():
        return json.loads(f.read_text(encoding="utf-8"))
    pool = cf.ThreadPoolExecutor(max_workers=1)
    try:
        for attempt in range(tries):
            idx = (_GOOD[0] + attempt) % len(bt.OVERPASS)  # 從上次成功的鏡像站開始
            url = bt.OVERPASS[idx]
            fut = pool.submit(lambda u=url: httpx.post(u, data={"data": query}, headers=bt.UA, timeout=deadline))
            try:
                r = fut.result(timeout=deadline + 5)
                if r.status_code == 200:
                    _GOOD[0] = idx
                    print(f"    ok {url.split('/')[2]}")
                    f.write_text(r.text, encoding="utf-8")
                    return r.json()
                print(f"    {url.split('/')[2]} {r.status_code}")
            except Exception as e:  # noqa: BLE001 逾時、連線錯誤都換下一個鏡像站
                print(f"    {url.split('/')[2]} {type(e).__name__}")
            time.sleep(3)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    raise RuntimeError("Overpass 一直失敗")


def fetch_ways(points: list[tuple[float, float]]) -> list[dict]:
    """一次查多座山周圍的道路（減少 Overpass 請求次數）。"""
    parts = "".join(f'way(around:{RADIUS_M},{la},{lo})["highway"];' for la, lo in points)
    return overpass_strict(f"[out:json][timeout:120];({parts});out geom;")["elements"]


def shortest_to_road(lat: float, lon: float, ways: list[dict]) -> tuple[list[tuple[float, float]], str] | None:
    pos: dict[int, tuple[float, float]] = {}
    adj: dict[int, list[tuple[int, float]]] = {}
    car_nodes: set[int] = set()
    for w in ways:
        tags = w.get("tags", {})
        hw = tags.get("highway", "")
        if hw not in WALK or tags.get("foot") == "no" or not w.get("geometry"):
            continue
        ids, geo = w["nodes"], w["geometry"]
        for nid, g in zip(ids, geo):
            if g:
                pos[nid] = (g["lat"], g["lon"])
        is_car = hw in CAR and tags.get("access") not in NO_CAR and tags.get("motor_vehicle") not in NO_CAR \
            and tags.get("motorcar") not in NO_CAR
        for a, b in zip(ids, ids[1:]):
            if a in pos and b in pos:
                d = bt.hav(pos[a], pos[b])
                adj.setdefault(a, []).append((b, d))
                adj.setdefault(b, []).append((a, d))
        if is_car:
            car_nodes.update(n for n in ids if n in pos)
    if not adj:
        return None
    start = min(adj, key=lambda n: bt.hav(pos[n], (lat, lon)))
    if bt.hav(pos[start], (lat, lon)) > SNAP_M:
        return None
    dist, prev = {start: 0.0}, {}
    heap = [(0.0, start)]
    goal = None
    while heap:
        d, n = heapq.heappop(heap)
        if d > dist.get(n, 1e18):
            continue
        if n in car_nodes:
            goal = n
            break
        for m, w in adj.get(n, []):
            nd = d + w
            if nd < dist.get(m, 1e18):
                dist[m], prev[m] = nd, n
                heapq.heappush(heap, (nd, m))
    if goal is None:
        return None
    path = [goal]
    while path[-1] != start:
        path.append(prev[path[-1]])
    pts = [pos[n] for n in path]           # 登山口 → 山頂
    pts.append((lat, lon))
    return pts, "road" if goal != start else "summit-road"


def fill_missing() -> None:
    """補跑：只處理有山頂座標、但上次沒算出軌跡的山（一次一座、半徑縮小，避開 Overpass 逾時）。"""
    global RADIUS_M
    RADIUS_M = 1500
    small = {p["no"]: p for p in json.loads((DATA / "small100.json").read_text(encoding="utf-8"))["peaks"]}
    meta = json.loads((DATA / "small_tracks.json").read_text(encoding="utf-8"))
    todo = [int(k) for k, v in meta["peaks"].items() if "lat" in v and not v.get("file")]
    print(f"補跑 {len(todo)} 座：{todo}")
    for no in todo:
        e = meta["peaks"][str(no)]
        try:
            ways = fetch_ways([(e["lat"], e["lon"])])
        except RuntimeError as err:
            print(f"  #{no}: {err}")
            continue
        meta["peaks"][str(no)] = build_one(small[no], {"lat": e["lat"], "lon": e["lon"], "osm": e["osm"]}, ways)
        time.sleep(2)
    (DATA / "small_tracks.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"完成：軌跡 {sum(1 for v in meta['peaks'].values() if v.get('file'))}/100")


def build_one(p: dict, c: dict, ways: list[dict]) -> dict:
    entry = {"name": p["name"], "lat": c["lat"], "lon": c["lon"], "osm": c["osm"]}
    res = shortest_to_road(c["lat"], c["lon"], ways)
    if not res:
        print(f"  #{p['no']} {p['name']}: 找不到路網")
        return entry
    pts, kind = res
    rs = bt.resample(pts, bt.SAMPLE_M) if len(pts) > 1 else pts
    elev = bt.elevations(rs)
    up, down = bt.climb(elev)
    dist = sum(bt.hav(a, b) for a, b in zip(pts, pts[1:]))
    vals = [z for z in elev if z is not None]
    fname = f"small-{p['no']}.gpx"
    bt.write_gpx(TRACKS / fname, f"小百岳 #{p['no']} {p['name']}（最近車道 → 山頂）",
                 [[(la, lo, z) for (la, lo), z in zip(rs, elev)]],
                 [{"name": p["name"], "lat": c["lat"], "lon": c["lon"], "ele": p["height_m"]},
                  {"name": "登山口（最近車道）", "lat": pts[0][0], "lon": pts[0][1]}], c["osm"])
    entry.update({
        "file": fname, "distance_km": round(dist / 1000, 2), "ascent_m": round(up), "descent_m": round(down),
        "max_ele_m": round(max(vals)) if vals else None, "start_ele_m": round(vals[0]) if vals else None,
        "trailhead": {"lat": round(pts[0][0], 6), "lon": round(pts[0][1], 6)},
        "road_to_summit": kind == "summit-road" or dist < 150,
    })
    print(f"  #{p['no']} {p['name']}: {dist / 1000:.2f} km，上升 {up:.0f} m，下降 {down:.0f} m")
    return entry


def main() -> None:
    if "--fill" in sys.argv:
        return fill_missing()
    small = json.loads((DATA / "small100.json").read_text(encoding="utf-8"))["peaks"]
    print("1/3 山頂座標（OSM）")
    cache = Path(__file__).resolve().parent / ".small_peaks_cache.json"
    if cache.exists():
        peaks = {int(k): v for k, v in json.loads(cache.read_text(encoding="utf-8")).items()}
    else:
        peaks = pick_peaks(small)
        cache.write_text(json.dumps(peaks), encoding="utf-8")
    missing = [p["name"] for p in small if p["no"] not in peaks]
    print(f"  有座標 {len(peaks)}/100；缺：{missing}")

    print("2/3 從最近車道到山頂的最短步行路線")
    TRACKS.mkdir(parents=True, exist_ok=True)
    out: dict[str, dict] = {}
    by_no = {p["no"]: p for p in small}
    order = sorted(peaks)
    ways_by_no: dict[int, list[dict]] = {}
    for i in range(0, len(order), BATCH):
        group = order[i:i + BATCH]
        try:
            ways = fetch_ways([(peaks[n]["lat"], peaks[n]["lon"]) for n in group])
        except RuntimeError as e:
            print(f"  批次 {group}: {e}")
            ways = []
        for n in group:
            ways_by_no[n] = ways
        print(f"  已下載路網 {min(i + BATCH, len(order))}/{len(order)}（{len(ways)} 條路）")
        time.sleep(2)  # 對 Overpass 客氣一點
    for no in order:
        p, c = by_no[no], peaks[no]
        res = shortest_to_road(c["lat"], c["lon"], ways_by_no[no])
        entry = {"name": p["name"], "lat": c["lat"], "lon": c["lon"], "osm": c["osm"]}
        if not res:
            print(f"  #{no} {p['name']}: 找不到路網")
            out[str(no)] = entry
            continue
        pts, kind = res
        rs = bt.resample(pts, bt.SAMPLE_M) if len(pts) > 1 else pts
        elev = bt.elevations(rs)
        up, down = bt.climb(elev)
        dist = sum(bt.hav(a, b) for a, b in zip(pts, pts[1:]))
        vals = [z for z in elev if z is not None]
        fname = f"small-{no}.gpx"
        bt.write_gpx(TRACKS / fname, f"小百岳 #{no} {p['name']}（最近車道 → 山頂）",
                     [[(la, lo, z) for (la, lo), z in zip(rs, elev)]],
                     [{"name": p["name"], "lat": c["lat"], "lon": c["lon"], "ele": p["height_m"]},
                      {"name": "登山口（最近車道）", "lat": pts[0][0], "lon": pts[0][1]}], c["osm"])
        entry.update({
            "file": fname, "distance_km": round(dist / 1000, 2), "ascent_m": round(up), "descent_m": round(down),
            "max_ele_m": round(max(vals)) if vals else None, "start_ele_m": round(vals[0]) if vals else None,
            "trailhead": {"lat": round(pts[0][0], 6), "lon": round(pts[0][1], 6)},
            "road_to_summit": kind == "summit-road" or dist < 150,
        })
        out[str(no)] = entry
        print(f"  #{no} {p['name']}: {dist / 1000:.2f} km，上升 {up:.0f} m，下降 {down:.0f} m")

    print("3/3 存檔")
    meta = {
        "source": "山頂與路網：© OpenStreetMap contributors（ODbL）；海拔：SRTM 30 m（OpenTopoData）",
        "note": "路線是由 OSM 路網自動算出「最近可開車抵達的道路 → 山頂」的最短步行路徑（單程），不一定是最熱門或最好走的登山口；"
                "海拔為 30 m 網格估算，矮山與陡坡誤差較大。請搭配正式地圖與現場指標。",
        "built_at": time.strftime("%Y-%m-%d"),
        "peaks": out,
    }
    (DATA / "small_tracks.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    n = sum(1 for v in out.values() if v.get("file"))
    print(f"完成：座標 {len(out)}/100，軌跡 {n}/100")


if __name__ == "__main__":
    main()
