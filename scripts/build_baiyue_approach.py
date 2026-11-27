"""百岳「從登山口到山頂」的完整路線（離線，只用已建好的百岳軌跡 data/tracks/osm-*.gpx）。

OSM 的百岳路線常常只是一段（例如「玉山北峰步道」只有排雲到北峰的 2.5 公里），直接拿來估時間會太短。
這裡把所有百岳軌跡接成路網（不同路線的點相距 40 公尺內視為相連），
對每座百岳從山頂往外找「路網的盡頭」（只連一邊的端點），優先取在道路旁（150 公尺內）、
海拔比山頂低 400 公尺以上、走起來最省時的盡頭當登山口，算出 登山口 → 山頂 的距離、上升下降、DIN 33466 時間，並輸出 GPX。

執行：.venv\\Scripts\\python.exe scripts\\build_baiyue_approach.py
結果：data/baiyue_approach.json、data/tracks/ap-<排名>.gpx
"""

from __future__ import annotations

import heapq
import importlib.util
import json
import math
import re
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("build_tracks", HERE / "build_tracks.py")
bt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bt)
DATA, TRACKS = bt.DATA, bt.TRACKS
_st_spec = importlib.util.spec_from_file_location("build_small_tracks", HERE / "build_small_tracks.py")
st = importlib.util.module_from_spec(_st_spec)
_st_spec.loader.exec_module(st)
ROAD_M = 150   # 盡頭離可開車道路多近才算登山口
ROADS = "primary|secondary|tertiary|unclassified|residential|service|track|trunk|primary_link|secondary_link|tertiary_link"


def near_road(points: list[tuple[float, float]]) -> list[bool]:
    """每個盡頭 150 公尺內有沒有道路（Overpass，每次查 10 點、結果快取）。"""
    out = []
    for i in range(0, len(points), 10):
        group = points[i:i + 10]
        parts = "".join(f'way(around:{ROAD_M},{la},{lo})["highway"~"^({ROADS})$"];' for la, lo in group)
        try:
            ways = st.overpass_strict(f"[out:json][timeout:90];({parts});out geom;", deadline=100)["elements"]
        except RuntimeError:
            out += [False] * len(group)
            continue
        for la, lo in group:
            out.append(any(bt.hav((la, lo), (g["lat"], g["lon"])) <= ROAD_M for w in ways for g in w.get("geometry", [])))
    return out
JOIN_M = 40
SNAP_M = 400
MIN_DROP_M = 400
MAX_TRAILHEAD_M = 3280   # 台灣最高的公路（武嶺）約 3275 公尺，比它高的盡頭只是 OSM 路段斷點，不是登山口
TRKPT = re.compile(r'<trkpt lat="([-\d.]+)" lon="([-\d.]+)">(?:<ele>([-\d.]+)</ele>)?')
SEG = re.compile(r"<trkseg>(.*?)</trkseg>", re.S)


def din_hours(km: float, up: float, down: float) -> float:
    h, v = km / 4, up / 300 + down / 500
    return max(h, v) + min(h, v) / 2


def main() -> None:
    meta = json.loads((DATA / "tracks.json").read_text(encoding="utf-8"))["tracks"]
    coords = json.loads((DATA / "peak_coords.json").read_text(encoding="utf-8"))
    ranks = {p["name"]: p["rank"] for p in json.loads((DATA / "baiyue.json").read_text(encoding="utf-8"))}

    # 1. 讀所有百岳軌跡，建路網：節點 = 軌跡點；同一段相鄰點相連；不同段的點 40 公尺內相連
    pos: list[tuple[float, float, float | None]] = []
    label: list[str] = []
    adj: dict[int, list[tuple[int, float]]] = {}

    def link(a, b):
        d = bt.hav(pos[a][:2], pos[b][:2])
        adj.setdefault(a, []).append((b, d))
        adj.setdefault(b, []).append((a, d))

    seg_ends = []
    for slug, t in meta.items():
        text = (TRACKS / t["file"]).read_text(encoding="utf-8")
        for seg in SEG.findall(text):
            pts = [(float(a), float(b), float(c) if c else None) for a, b, c in TRKPT.findall(seg)]
            if len(pts) < 2:
                continue
            base = len(pos)
            pos.extend(pts)
            label.extend([t["name"]] * len(pts))
            for i in range(base, base + len(pts) - 1):
                link(i, i + 1)
            seg_ends += [base, base + len(pts) - 1]
    # 格點加速：找 40 公尺內不同段的點
    cell = 0.0006
    grid: dict[tuple[int, int], list[int]] = {}
    for i, (la, lo, _) in enumerate(pos):
        grid.setdefault((int(la / cell), int(lo / cell)), []).append(i)
    joins = 0
    for i, (la, lo, _) in enumerate(pos):
        ci, cj = int(la / cell), int(lo / cell)
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for j in grid.get((ci + di, cj + dj), []):
                    if j > i and label[j] != label[i] and bt.hav(pos[i][:2], pos[j][:2]) <= JOIN_M:
                        link(i, j)
                        joins += 1
    # 盡頭：段的端點，且附近（40 公尺內）沒有連到其他段
    dead = {e for e in seg_ends if len(adj.get(e, [])) <= 1}
    print(f"路網：{len(pos)} 點、跨路線連接 {joins}、盡頭 {len(dead)}")
    dead_list = sorted(dead)
    flags = near_road([pos[e][:2] for e in dead_list])
    on_road = {e for e, ok in zip(dead_list, flags) if ok}
    print(f"  其中在道路旁（{ROAD_M} 公尺內）的盡頭 {len(on_road)} 個")

    # 2. 每座百岳：山頂 → 各盡頭，用 Tobler 健行時間當權重（上坡較慢），找最省時的登山口
    def edge_hours(a, b, d):
        za, zb = pos[a][2], pos[b][2]
        slope = ((za - zb) / d) if (za is not None and zb is not None and d > 0) else 0   # 從 b 走到 a（往山頂方向）的坡度
        return d / 1000 / max(6 * math.exp(-3.5 * abs(slope + 0.05)), 0.3)

    out = {}
    for old in TRACKS.glob("ap-*.gpx"):
        old.unlink()
    for name, c in coords.items():
        top = min(range(len(pos)), key=lambda i: bt.hav((c["lat"], c["lon"]), pos[i][:2]))
        if bt.hav((c["lat"], c["lon"]), pos[top][:2]) > SNAP_M:
            continue
        top_ele = pos[top][2] or float(c.get("ele") or 0)
        cost, prev = {top: 0.0}, {}
        heap = [(0.0, top)]
        while heap:
            h, n = heapq.heappop(heap)
            if h > cost.get(n, 1e18):
                continue
            for m, d in adj.get(n, []):
                nh = h + edge_hours(n, m, d)   # 反向找：成本是「從 m 往 n（往山頂）」的時間
                if nh < cost.get(m, 1e18):
                    cost[m], prev[m] = nh, n
                    heapq.heappush(heap, (nh, m))
        cands = [e for e in dead if e in cost and pos[e][2] is not None and pos[e][2] <= min(top_ele - MIN_DROP_M, MAX_TRAILHEAD_M)]
        if not cands:
            continue
        # 優先用「在道路旁」的盡頭（真正的登山口）中最省時的；沒有才退而求其次：
        # 在不超過最省時 1.25 倍時間的盡頭裡挑海拔最低的
        road_c = [e for e in cands if e in on_road]
        if road_c:
            th = min(road_c, key=lambda e: cost[e])
        else:
            best = min(cost[e] for e in cands)
            th = min((e for e in cands if cost[e] <= best * 1.25), key=lambda e: (pos[e][2], cost[e]))
        path = [th]
        while path[-1] != top:
            path.append(prev[path[-1]])
        pts = [pos[i] for i in path]                        # 登山口 → 山頂
        dist = sum(bt.hav(a[:2], b[:2]) for a, b in zip(pts, pts[1:]))
        up, down = bt.climb([p[2] for p in pts])
        via = []
        for i in path:
            if label[i] not in via:   # 路線名稱依第一次經過的順序列出，不重複
                via.append(label[i])
        rank = ranks.get(name)
        fname = f"ap-{rank}.gpx"
        bt.write_gpx(TRACKS / fname, f"{name}（登山口 → 山頂）", [pts],
                     [{"name": name, "lat": c["lat"], "lon": c["lon"], "ele": c.get("ele")},
                      {"name": "登山口（路線最低端）", "lat": pts[0][0], "lon": pts[0][1]}], 0, "relation")
        g = (TRACKS / fname).read_text(encoding="utf-8")
        g = g.replace('<link href="https://www.openstreetmap.org/relation/0"><text>OpenStreetMap relation 0</text></link>', "")
        (TRACKS / fname).write_text(g, encoding="utf-8")
        km = dist / 1000
        out[name] = {
            "file": fname, "distance_km": round(km, 1), "ascent_m": round(up), "descent_m": round(down),
            "trailhead": {"lat": round(pts[0][0], 6), "lon": round(pts[0][1], 6), "ele": round(pts[0][2]) if pts[0][2] is not None else None},
            "summit_ele_m": round(top_ele) if top_ele else None,
            "time_up_h": round(din_hours(km, up, down), 2),
            "round_trip_h": round(din_hours(km * 2, up + down, down + up), 2),
            "via": via,
            "trailhead_on_road": th in on_road,
        }
        print(f"  {name}: 登山口 {out[name]['trailhead']['ele']} m，{km:.1f} km ↑{up:.0f} ↓{down:.0f}，上山 {din_hours(km, up, down):.1f} h（經 {'→'.join(via)}）")
    meta_out = {
        "source": "由百岳軌跡（© OpenStreetMap contributors，ODbL；海拔 SRTM 30 m）接成路網自動計算",
        "note": "登山口取路網盡頭中海拔比山頂低 400 公尺以上（且不高於 3280 公尺）、走起來最省時的一端；時間依 DIN 33466，不含休息，多日行程為總步行時間。"
                "路網只含 OSM 上有的百岳路線，實際常用登山口可能不同。",
        "built_at": time.strftime("%Y-%m-%d"),
        "peaks": out,
    }
    (DATA / "baiyue_approach.json").write_text(json.dumps(meta_out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"完成：{len(out)} 座百岳有完整登山口路線")


if __name__ == "__main__":
    main()
