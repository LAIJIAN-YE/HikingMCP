"""郊山縱走路線（離線執行，結果存進 data/traverses.json 與 tracks/tv-*.gpx）。

很多常走的縱走在 OSM 上沒有一條叫這個名字的路線（例如三員縱走＝三腳南山→員潭子坑山），
所以用「依序經過的山頭」定義，沿 OSM 路網算出：
1. 山頂座標：OSM natural=peak，名稱相符、位在指定範圍內；同名多座時取讓整條路線最短的組合。
2. 路線：起點山頭下到最近的車道（登山口）→ 依序走到每座山頭 → 終點山頭下到最近的車道。
   山頭之間走最短路徑，車道的成本加倍（盡量走步道）；繞路超過直線 3 倍＋1 公里就判定路網不通，不收。
3. 海拔：SRTM 30 m（OpenTopoData）；爬升計算與其他步道相同。

清單（TRAVERSES）只放山頭名稱與大致範圍；找不到山頭或路網不通的會印出來並略過，不會產生猜測的路線。
資料：© OpenStreetMap contributors（ODbL）；SRTM 30 m（OpenTopoData）。
執行：.venv\\Scripts\\python.exe scripts\\build_traverses.py
"""

from __future__ import annotations

import heapq
import importlib.util
import itertools
import json
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("build_small_tracks", HERE / "build_small_tracks.py")
st = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(st)
bt = st.bt
DATA, TRACKS = bt.DATA, bt.TRACKS

# id 固定（檔名 tv-<id>.gpx、分享連結都用它），新增請用新的號碼，不要重用。
# stops：依序經過的山頭，每站可列多個 OSM 上可能的名稱（name 或 alt_name）；bbox＝(南, 西, 北, 東) 大致範圍。
TRAVERSES = [
    {"id": 1, "name": "三員縱走", "stops": [["三角山"], ["長坑山", "三角山北峰"], ["雙峰山"], ["雙峰山北峰"], ["員屯山"]],
     "bbox": (24.4, 120.76, 24.49, 120.82)},   # 苗栗三義 → 銅鑼
    {"id": 2, "name": "皇帝殿東西峰縱走", "stops": [["皇帝殿東峰"], ["皇帝殿西峰"]], "bbox": (24.95, 121.6, 25.05, 121.75)},
    {"id": 3, "name": "平溪三尖縱走（孝子山、慈母峰、普陀山）", "stops": [["孝子山"], ["慈母峰"], ["普陀山"]],
     "bbox": (25.0, 121.7, 25.08, 121.8)},
    {"id": 4, "name": "筆架連峰縱走", "stops": [["筆架山"], ["二格山"]], "bbox": (24.9, 121.6, 25.0, 121.72)},
    {"id": 5, "name": "大尖山－四分尾山縱走", "stops": [["汐止大尖山", "大尖山"], ["四分尾山"]], "bbox": (25.03, 121.62, 25.12, 121.72)},
    {"id": 6, "name": "茶壺山－半屏山－燦光寮山縱走", "stops": [["無耳茶壺山", "茶壺山"], ["半屏山"], ["燦光寮山"]],
     "bbox": (25.07, 121.82, 25.15, 121.9)},
    {"id": 7, "name": "大屯連峰縱走", "stops": [["大屯山", "大屯山主峰"], ["大屯南峰", "大屯山南峰"], ["大屯西峰", "大屯山西峰"]],
     "bbox": (25.15, 121.47, 25.2, 121.54)},
    {"id": 8, "name": "七星山主峰－東峰縱走", "stops": [["七星山主峰", "七星山"], ["七星山東峰"]], "bbox": (25.15, 121.53, 25.2, 121.57)},
    # id 9 曾用於那結山－外那結山（OSM 沒有外那結山），不要重用
    {"id": 10, "name": "加里山－哈堪尼山縱走", "stops": [["哈堪尼山"], ["加里山"]], "bbox": (24.48, 120.98, 24.62, 121.15)},
    {"id": 11, "name": "鳶嘴稍來縱走", "stops": [["鳶嘴山"], ["稍來山"]], "bbox": (24.18, 120.92, 24.32, 121.06)},
]

DETOUR = 3.0          # 山頭之間路線長度 ≤ 直線 × 3 + 1 公里
DETOUR_ADD_M = 1000
CAR_COST = 2.0        # 車道成本加倍：盡量走步道
STEP_M = 60
MAX_PTS = 400


def resolve_peaks() -> dict[str, list[dict]]:
    names = sorted({n for t in TRAVERSES for stop in t["stops"] for n in stop})
    rx = "|".join(names)
    bb = "(21.8,119.9,25.4,122.1)"
    raw = st.overpass_strict(f'[out:json][timeout:170];(node["natural"="peak"]["name"~"^({rx})$"]{bb};'
                             f'node["natural"="peak"]["alt_name"~"(^|;)({rx})(;|$)"]{bb};);out;', deadline=170)
    found: dict[str, list[dict]] = {}
    for e in raw["elements"]:
        tags = e["tags"]
        if not tags.get("name"):
            continue
        p = {"id": e["id"], "lat": e["lat"], "lon": e["lon"], "name": tags["name"]}
        for n in {tags["name"], *tags.get("alt_name", "").split(";")}:
            if n.strip():
                found.setdefault(n.strip(), []).append(p)
    return found


def pick_chain(t: dict, found: dict[str, list[dict]]) -> list[dict] | None:
    s, w, n, e = t["bbox"]
    options = []
    for stop in t["stops"]:
        c = [p for name in stop for p in found.get(name, []) if s <= p["lat"] <= n and w <= p["lon"] <= e]
        if not c:
            print(f"  {t['name']}：找不到 {'／'.join(stop)}")
            return None
        options.append(c)
    best = min(itertools.product(*options),
               key=lambda ch: sum(bt.hav((a["lat"], a["lon"]), (b["lat"], b["lon"])) for a, b in zip(ch, ch[1:])))
    return list(best)


def sample_points(chain: list[dict]) -> list[tuple[float, float]]:
    """查路網用的點：每座山頭，加上山頭之間每 2 公里一點（路網要涵蓋整條稜線）。"""
    pts = []
    for a, b in zip(chain, chain[1:] + [None]):
        pa = (a["lat"], a["lon"])
        pts.append(pa)
        if b:
            pb = (b["lat"], b["lon"])
            k = int(bt.hav(pa, pb) // 2000)
            pts += [(pa[0] + (pb[0] - pa[0]) * i / (k + 1), pa[1] + (pb[1] - pa[1]) * i / (k + 1)) for i in range(1, k + 1)]
    return pts


def walk(ways: list[dict], a: tuple[float, float], b: tuple[float, float]) -> list[tuple[float, float]] | None:
    """山頭 a → 山頭 b 的最短步行路徑（車道成本加倍）。"""
    pos, adj, car = st.build_graph(ways)
    if not adj:
        return None
    snap = lambda p: min(adj, key=lambda x: bt.hav(pos[x], p))
    s, g = snap(a), snap(b)
    if bt.hav(pos[s], a) > st.SNAP_M or bt.hav(pos[g], b) > st.SNAP_M:
        return None
    dist, prev = {s: 0.0}, {}
    heap = [(0.0, s)]
    while heap:
        d, x = heapq.heappop(heap)
        if x == g:
            break
        if d > dist.get(x, 1e18):
            continue
        for y, w, _ in adj.get(x, []):
            nd = d + w * (CAR_COST if x in car and y in car else 1.0)
            if nd < dist.get(y, 1e18):
                dist[y], prev[y] = nd, x
                heapq.heappush(heap, (nd, y))
    if g not in dist:
        return None
    path = [g]
    while path[-1] != s:
        path.append(prev[path[-1]])
    pts = [a] + [pos[x] for x in reversed(path)] + [b]
    length = sum(bt.hav(p, q) for p, q in zip(pts, pts[1:]))
    if length > bt.hav(a, b) * DETOUR + DETOUR_ADD_M:
        return None
    return pts


def build_one(t: dict, chain: list[dict]) -> list[tuple[float, float]] | None:
    # 頭尾山頭查 4 公里內的路（登山口可能離山頂較遠），中間的查 2 公里
    pts = sample_points(chain)
    ends = [(chain[0]["lat"], chain[0]["lon"]), (chain[-1]["lat"], chain[-1]["lon"])]
    q = "".join(f'way(around:{4000 if p in ends else st.RADIUS_M},{p[0]},{p[1]})["highway"];' for p in pts)
    ways = list({w["id"]: w for w in st.overpass_strict(f"[out:json][timeout:150];({q});out geom;", deadline=150)["elements"]}.values())
    peaks = [(p["lat"], p["lon"]) for p in chain]
    first = st.routes_to_roads(*peaks[0], ways, k=1)
    last = st.routes_to_roads(*peaks[-1], ways, k=1)
    if not first or not last:
        print(f"  {t['name']}：起點或終點山頭找不到下山到車道的路")
        return None
    pts = list(first[0]["pts"])                       # 登山口 → 第一座山頭
    for a, b in zip(peaks, peaks[1:]):
        leg = walk(ways, a, b)
        if not leg:
            print(f"  {t['name']}：{chain[peaks.index(a)]['name']} → {chain[peaks.index(b)]['name']} 路網不通或繞太遠")
            return None
        pts += leg[1:]
    pts += list(reversed(last[0]["pts"]))[1:]          # 最後一座山頭 → 登山口
    return pts


def main() -> None:
    print("1/3 找山頭")
    found = resolve_peaks()
    print("2/3 算路線")
    built = []
    for t in TRAVERSES:
        chain = pick_chain(t, found)
        if not chain:
            continue
        pts = build_one(t, chain)
        if pts:
            built.append((t, chain, pts))
            print(f"  {t['name']}：{sum(bt.hav(p, q) for p, q in zip(pts, pts[1:])) / 1000:.1f} 公里")
        time.sleep(1)
    print("3/3 海拔、爬升、GPX")
    for old in TRACKS.glob("tv-*.gpx"):
        old.unlink()
    out = []
    for t, chain, pts in built:
        dist = sum(bt.hav(p, q) for p, q in zip(pts, pts[1:]))
        rs = bt.resample(pts, max(STEP_M, dist / MAX_PTS))
        elev = bt.elevations(rs)
        up, down = bt.climb(elev)
        vals = [z for z in elev if z is not None]
        seg = [(la, lo, z) for (la, lo), z in zip(rs, elev)]
        fname = f"tv-{t['id']}.gpx"
        wpts = [{"name": "登山口（起點）", "lat": rs[0][0], "lon": rs[0][1]}] + \
               [{"name": p["name"], "lat": p["lat"], "lon": p["lon"]} for p in chain] + \
               [{"name": "登山口（終點）", "lat": rs[-1][0], "lon": rs[-1][1]}]
        bt.write_gpx(TRACKS / fname, t["name"], [seg], wpts, chain[0]["id"], "node")
        out.append({
            "id": f"tv{t['id']}", "name": t["name"], "traverse": True,
            "loop": bt.hav(rs[0], rs[-1]) < 300,      # 頭尾都從同一個登山口上下：O 型
            "peaks": [{"name": p["name"], "osm": f"node/{p['id']}", "lat": p["lat"], "lon": p["lon"]} for p in chain],
            "osm": f"node/{chain[0]['id']}", "file": fname,
            "distance_km": round(dist / 1000, 2), "ascent_m": round(up), "descent_m": round(down),
            "max_ele_m": round(max(vals)) if vals else None, "start_ele_m": round(elev[0]) if elev[0] is not None else None,
            "trailhead": {"lat": round(rs[0][0], 6), "lon": round(rs[0][1], 6)},
            "end": {"lat": round(rs[-1][0], 6), "lon": round(rs[-1][1], 6)},
            "segments": 1,
        })
    meta = {
        "source": "路線：© OpenStreetMap contributors（ODbL），依序經過的山頭沿 OSM 路網計算；海拔：SRTM 30 m（OpenTopoData）",
        "note": "縱走路線為「登山口 → 依序經過各山頭 → 另一端登山口」的路網最短路徑估算，起訖點不同，需安排接駁或原路折返。"
                "實際路線、岔路與封閉狀況請以現地與當地公告為準。",
        "built_at": time.strftime("%Y-%m-%d"),
        "trails": out,
    }
    (DATA / "traverses.json").write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"完成：{len(out)}／{len(TRAVERSES)} 條縱走")


if __name__ == "__main__":
    main()
