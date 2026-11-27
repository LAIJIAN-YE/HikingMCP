"""建置小百岳的登頂軌跡、距離、爬升與 GPX（離線執行，結果存進 src/hiking_mcp/data/）。

小百岳多半沒有 OSM「登山路線關係」，所以改用路網計算：
1. 山頂座標：OSM 的 natural=peak，名稱（或別名）相符，標高最接近者。
2. 路線：抓山頂 2 公里內的 OSM 道路與步道，從山頂沿可步行的路段找「可開車抵達的道路」，
   取最短的一條，再挑登山口不同、路線差異夠大的其他條（最多 3 條），各自產生 GPX。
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


MAX_ROUTES = 3
MIN_TRAILHEAD_GAP_M = 400      # 不同登山口至少相距多遠
MAX_SHARED = 0.6               # 跟已選路線重疊超過這個比例就不算另一條
MAX_ROUTE_M = 12000


def build_graph(ways: list[dict]):
    pos: dict[int, tuple[float, float]] = {}
    adj: dict[int, list[tuple[int, float, str]]] = {}
    car_nodes: dict[int, str] = {}
    for w in ways:
        tags = w.get("tags", {})
        hw = tags.get("highway", "")
        if hw not in WALK or tags.get("foot") == "no" or not w.get("geometry"):
            continue
        ids, geo = w["nodes"], w["geometry"]
        for nid, g in zip(ids, geo):
            if g:
                pos[nid] = (g["lat"], g["lon"])
        name = tags.get("name", "")
        label = name if hw not in CAR else ""   # 步道名稱（車道名稱另外記在登山口）
        for a, b in zip(ids, ids[1:]):
            if a in pos and b in pos:
                d = bt.hav(pos[a], pos[b])
                adj.setdefault(a, []).append((b, d, label))
                adj.setdefault(b, []).append((a, d, label))
        is_car = hw in CAR and tags.get("access") not in NO_CAR and tags.get("motor_vehicle") not in NO_CAR \
            and tags.get("motorcar") not in NO_CAR
        if is_car:
            for n in ids:
                if n in pos:
                    car_nodes[n] = car_nodes.get(n) or name
    return pos, adj, car_nodes


def routes_to_roads(lat: float, lon: float, ways: list[dict], k: int = MAX_ROUTES) -> list[dict]:
    """從山頂往外找多個「可開車抵達的道路」：最短的一條，再挑登山口不同、路線差異夠大的其他條。"""
    pos, adj, car_nodes = build_graph(ways)
    if not adj:
        return []
    start = min(adj, key=lambda n: bt.hav(pos[n], (lat, lon)))
    if bt.hav(pos[start], (lat, lon)) > SNAP_M:
        return []
    dist, prev, plabel = {start: 0.0}, {}, {}
    heap = [(0.0, start)]
    reached: list[int] = []
    while heap:
        d, n = heapq.heappop(heap)
        if d > dist.get(n, 1e18) or d > MAX_ROUTE_M:
            continue
        if n in car_nodes:
            reached.append(n)       # 到了車道就不再往外（車道上的路不算登山路線）
            if n == start:
                break
            continue
        for m, w, lab in adj.get(n, []):
            nd = d + w
            if nd < dist.get(m, 1e18):
                dist[m], prev[m], plabel[m] = nd, n, lab
                heapq.heappush(heap, (nd, m))
    if not reached:
        return []
    best = dist[reached[0]]
    chosen: list[dict] = []
    for goal in reached:  # 已依距離由近到遠
        if dist[goal] > max(3 * best, best + 3000):
            break
        path = [goal]
        while path[-1] != start:
            path.append(prev[path[-1]])
        edges = set(zip(path, path[1:]))
        if any(bt.hav(pos[goal], c["pos"]) < MIN_TRAILHEAD_GAP_M for c in chosen):
            continue
        if chosen:
            seg_len = {e: bt.hav(pos[e[0]], pos[e[1]]) for e in edges}
            total = sum(seg_len.values()) or 1
            if any(sum(v for e, v in seg_len.items() if e in c["edges"]) / total > MAX_SHARED for c in chosen):
                continue
        # 路線名稱：沿途最常出現的步道名，沒有就用登山口的道路名
        names: dict[str, float] = {}
        for n in path[:-1]:
            if plabel.get(n):
                names[plabel[n]] = names.get(plabel[n], 0) + 1
        trail = max(names, key=names.get) if names else ""
        pts = [pos[n] for n in path] + [(lat, lon)]      # 登山口 → 山頂
        chosen.append({"pos": pos[goal], "edges": edges, "pts": pts, "trail": trail, "road": car_nodes.get(goal, ""),
                       "kind": "summit-road" if goal == start else "road"})
        if len(chosen) >= k:
            break
    return chosen


def build_one(p: dict, c: dict, ways: list[dict]) -> dict:
    entry = {"name": p["name"], "lat": c["lat"], "lon": c["lon"], "osm": c["osm"]}
    found = routes_to_roads(c["lat"], c["lon"], ways)
    if not found:
        print(f"  #{p['no']} {p['name']}: 找不到路網")
        return entry
    routes = []
    for i, r in enumerate(found, 1):
        pts = r["pts"]
        rs = bt.resample(pts, bt.SAMPLE_M) if len(pts) > 1 else pts
        elev = bt.elevations(rs)
        up, down = bt.climb(elev)
        dist = sum(bt.hav(a, b) for a, b in zip(pts, pts[1:]))
        vals = [z for z in elev if z is not None]
        fname = f"small-{p['no']}.gpx" if i == 1 else f"small-{p['no']}-{i}.gpx"
        label = r["trail"] or (f"由{r['road']}" if r["road"] else f"路線 {i}")
        bt.write_gpx(TRACKS / fname, f"小百岳 #{p['no']} {p['name']}：{label}",
                     [[(la, lo, z) for (la, lo), z in zip(rs, elev)]],
                     [{"name": p["name"], "lat": c["lat"], "lon": c["lon"], "ele": p["height_m"]},
                      {"name": f"登山口（{r['road'] or '車道'}）", "lat": pts[0][0], "lon": pts[0][1]}], c["osm"], "node")
        routes.append({
            "file": fname, "label": label, "trail_name": r["trail"], "road_name": r["road"],
            "distance_km": round(dist / 1000, 2), "ascent_m": round(up), "descent_m": round(down),
            "max_ele_m": round(max(vals)) if vals else None, "start_ele_m": round(vals[0]) if vals else None,
            "trailhead": {"lat": round(pts[0][0], 6), "lon": round(pts[0][1], 6)},
            "road_to_summit": r["kind"] == "summit-road" or dist < 150,
        })
    entry.update({k: v for k, v in routes[0].items()})   # 第一條（最短）也放在最外層，相容舊格式
    entry["routes"] = routes
    print(f"  #{p['no']} {p['name']}: " + "；".join(f"{x['label']} {x['distance_km']} km ↑{x['ascent_m']} m" for x in routes))
    return entry


def main() -> None:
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

    print("2/3 路網（有本機快取就不再下載）與登頂路線")
    TRACKS.mkdir(parents=True, exist_ok=True)
    for old in TRACKS.glob("small-*.gpx"):
        old.unlink()
    out: dict[str, dict] = {}
    by_no = {p["no"]: p for p in small}
    order = sorted(peaks)
    for i in range(0, len(order), BATCH):
        group = order[i:i + BATCH]
        try:
            ways = fetch_ways([(peaks[n]["lat"], peaks[n]["lon"]) for n in group])
        except RuntimeError as e:
            print(f"  批次 {group}: {e}")
            ways = []
        for no in group:
            out[str(no)] = build_one(by_no[no], peaks[no], ways)

    print("3/3 存檔")
    meta = {
        "source": "山頂與路網：© OpenStreetMap contributors（ODbL）；海拔：SRTM 30 m（OpenTopoData）",
        "note": "路線由 OSM 路網自動算出：從不同的「可開車抵達的道路」走到山頂的最短步行路徑（單程，最多 3 條），"
                "不一定涵蓋所有登山口，也不一定是最熱門的一條；海拔為 30 m 網格估算，矮山與陡坡誤差較大。請搭配正式地圖與現場指標。",
        "built_at": time.strftime("%Y-%m-%d"),
        "peaks": out,
    }
    (DATA / "small_tracks.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    n = sum(1 for v in out.values() if v.get("file"))
    m = sum(len(v.get("routes", [])) for v in out.values())
    print(f"完成：座標 {len(out)}/100，有軌跡 {n}/100，共 {m} 條路線")


if __name__ == "__main__":
    main()
