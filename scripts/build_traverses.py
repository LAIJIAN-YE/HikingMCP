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
    # 北部
    {"id": 12, "name": "大崙頭山－大崙尾山縱走", "stops": [["大崙頭山"], ["大崙尾山"]], "bbox": (25.08, 121.55, 25.13, 121.61)},
    {"id": 13, "name": "猴山岳－二格山縱走", "stops": [["猴山岳"], ["二格山"]], "bbox": (24.95, 121.58, 25.0, 121.64)},
    {"id": 14, "name": "天上山－五城山縱走", "stops": [["天上山"], ["五城山"]], "bbox": (24.93, 121.43, 24.97, 121.49)},
    {"id": 15, "name": "牛埔頭山－南勢角山縱走（烘爐地）", "stops": [["牛埔頭山"], ["南勢角山"]], "bbox": (24.95, 121.46, 24.99, 121.51)},
    {"id": 16, "name": "白雞山－雞罩山縱走", "stops": [["白雞山"], ["雞罩山"]], "bbox": (24.87, 121.39, 24.91, 121.43)},
    {"id": 17, "name": "金面山－白石山縱走", "stops": [["金面山"], ["白石山"]], "bbox": (24.84, 121.3, 24.88, 121.35)},
    {"id": 18, "name": "姜子寮山－五分山縱走", "stops": [["姜子寮山"], ["五分山"]], "bbox": (25.03, 121.7, 25.09, 121.8)},
    {"id": 19, "name": "東眼山－拉卡山縱走", "stops": [["東眼山"], ["拉卡山"]], "bbox": (24.79, 121.4, 24.84, 121.46)},
    {"id": 20, "name": "拉拉山－塔曼山縱走", "stops": [["拉拉山"], ["塔曼山"]], "bbox": (24.69, 121.41, 24.75, 121.47)},
    {"id": 21, "name": "飛鳳山系縱走（石壁潭山、飛鳳山、中坑山）", "stops": [["石壁潭山"], ["飛鳳山"], ["中坑山"]],
     "bbox": (24.74, 121.09, 24.78, 121.13)},
    # 中部
    {"id": 22, "name": "向天湖山－光天高山縱走", "stops": [["向天湖山"], ["光天高山"]], "bbox": (24.55, 121.0, 24.59, 121.05)},
    {"id": 23, "name": "細道邦山－馬那邦山縱走", "stops": [["細道邦山"], ["馬那邦山"]], "bbox": (24.35, 120.89, 24.4, 120.93)},
    {"id": 24, "name": "頭嵙山－二嵙山縱走", "stops": [["頭嵙山"], ["二嵙山"]], "bbox": (24.16, 120.78, 24.21, 120.82)},
    # 南部
    {"id": 25, "name": "大凍山－霹靂山縱走", "stops": [["大凍山"], ["霹靂山"]], "bbox": (23.48, 120.69, 23.52, 120.74)},
    {"id": 26, "name": "太平山－梨子腳山縱走（太平雲梯）", "stops": [["太平山"], ["梨子腳山"]], "bbox": (23.55, 120.59, 23.58, 120.62)},
    {"id": 27, "name": "大崗山－小崗山縱走", "stops": [["大崗山"], ["小崗山"]], "bbox": (22.8, 120.32, 22.86, 120.36)},
    # 東部（宜蘭、花蓮、台東）
    {"id": 28, "name": "五峰旗山－鵲子山縱走", "stops": [["五峰旗山"], ["鵲子山"]], "bbox": (24.83, 121.73, 24.87, 121.78)},
    {"id": 29, "name": "三角崙山－五峰旗山縱走（抹茶山）", "stops": [["三角崙山"], ["北五峰旗山"], ["五峰旗山"]],
     "bbox": (24.83, 121.72, 24.87, 121.77)},
    {"id": 30, "name": "鶯子嶺－石坑山縱走", "stops": [["鶯子嶺"], ["石坑山", "石空山"]], "bbox": (24.89, 121.8, 24.92, 121.85)},
    {"id": 31, "name": "灣潭山－鶯子嶺縱走", "stops": [["灣潭山"], ["鶯子嶺"]], "bbox": (24.9, 121.8, 24.96, 121.83)},
    {"id": 32, "name": "大礁溪山－小礁溪山縱走", "stops": [["大礁溪山"], ["小礁溪山"]], "bbox": (24.81, 121.64, 24.83, 121.68)},
    {"id": 33, "name": "七星嶺－蘇澳山縱走", "stops": [["七星嶺"], ["蘇澳山"]], "bbox": (24.59, 121.83, 24.61, 121.86)},
    {"id": 34, "name": "舊寮山－新寮山縱走", "stops": [["舊寮山"], ["新寮山"]], "bbox": (24.58, 121.72, 24.61, 121.76)},
    {"id": 35, "name": "加禮宛山－北加禮宛山縱走", "stops": [["加禮宛山"], ["北加禮宛山"]], "bbox": (24.03, 121.55, 24.07, 121.58)},
    {"id": 36, "name": "初音山－初音山東峰縱走", "stops": [["初音山"], ["初音山東峰"]], "bbox": (23.96, 121.52, 23.98, 121.55)},
    {"id": 37, "name": "立霧山－大禮山縱走", "stops": [["立霧山"], ["大禮山"]], "bbox": (24.16, 121.6, 24.19, 121.65)},
    {"id": 38, "name": "砂卡噹山－大禮山縱走", "stops": [["砂卡噹山"], ["大禮山"]], "bbox": (24.16, 121.6, 24.17, 121.63)},
    {"id": 39, "name": "利基利基山－西加路蘭山縱走", "stops": [["利基利基山"], ["西加路蘭山"]], "bbox": (22.8, 121.14, 22.82, 121.18)},
]

DETOUR = 3.0          # 山頭之間路線長度 ≤ 直線 × 3 + 1 公里
DETOUR_ADD_M = 1000
CAR_COST = 2.0        # 車道成本加倍：盡量走步道
MAX_CAR_SHARE = 0.4   # 山頭之間超過 4 成是車道就不算縱走，不收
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
        c = list({p["id"]: p for name in stop for p in found.get(name, []) if s <= p["lat"] <= n and w <= p["lon"] <= e}.values())
        if not c:
            print(f"  {t['name']}：找不到 {'／'.join(stop)}")
            return None
        options.append(c)
    chains = [ch for ch in itertools.product(*options) if len({p["id"] for p in ch}) == len(ch)]   # 同一座山不重複當兩站
    if not chains:
        print(f"  {t['name']}：山頭重複，無法組成路線")
        return None
    best = min(chains,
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
    nodes = list(reversed(path))
    pts = [a] + [pos[x] for x in nodes] + [b]
    length = sum(bt.hav(p, q) for p, q in zip(pts, pts[1:]))
    if length > bt.hav(a, b) * DETOUR + DETOUR_ADD_M:
        return None
    on_car = sum(bt.hav(pos[x], pos[y]) for x, y in zip(nodes, nodes[1:]) if x in car and y in car)
    if length and on_car / length > MAX_CAR_SHARE:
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
            print(f"  {t['name']}：{chain[peaks.index(a)]['name']} → {chain[peaks.index(b)]['name']} 路網不通、繞太遠或多半走車道")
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
