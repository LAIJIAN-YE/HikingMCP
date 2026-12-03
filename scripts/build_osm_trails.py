"""從 OpenStreetMap 建置全台具名步道（離線執行，結果存進 src/hiking_mcp/data/osm_trails.json 與 tracks/ot-*.gpx）。

資料來源：OpenStreetMap（© OpenStreetMap contributors，ODbL），經 Overpass API。
- 具名的步道類路段：highway=path/footway/steps/track/bridleway，名稱含「步道、古道、山徑、登山、稜線、縱走…」
- 登山路線關係：route=hiking 與 route=foot（例如南港山縱走）
同名、相連（端點 80 公尺內）的路段合併成一條步道；海拔用 SRTM 30 m（OpenTopoData），50 公尺取樣。
已經在林業署步道、小百岳、百岳清單裡的同名步道會略過。

執行：.venv\\Scripts\\python.exe scripts\\build_osm_trails.py
"""

from __future__ import annotations

import importlib.util
import json
import math
import re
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

NAME_RX = "步道|古道|山徑|登山|稜線|縱走|健行|越嶺|親山|山道|岳道|嶺道"
KEEP = re.compile(NAME_RX)
SKIP = re.compile(r"(公園|校園|河濱|自行車|腳踏車|單車|人行|騎樓|捷運|車站|停車|商圈|廣場|運動場|球場|醫院|大學|國小|國中|高中|社區|中庭)")
JOIN_M = 80
MIN_KM = 0.3
MAX_PTS = 150
# 台灣本島＋離島，切成 0.5 度的方塊逐塊下載（Overpass 一次查全台會逾時）
TILES = [(la, lo, la + 0.5, lo + 0.5) for la in [21.85 + 0.5 * i for i in range(8)] for lo in [119.95 + 0.5 * j for j in range(5)]]
ISLANDS = [(22.3, 120.3, 22.4, 120.42), (22.0, 121.45, 22.1, 121.6), (22.6, 121.45, 22.7, 121.52),
           (23.15, 119.3, 23.8, 119.75), (24.35, 118.2, 24.55, 118.5), (25.9, 119.9, 26.4, 120.55)]


def fetch_tile(b) -> list[dict]:
    s, w, n, e = b
    bb = f"({s},{w},{n},{e})"
    q = (f'[out:json][timeout:170];(way["highway"~"^(path|footway|steps|track|bridleway)$"]["name"~"{NAME_RX}"]{bb};'
         f'relation["route"~"^(hiking|foot)$"]["name"]{bb};);out geom;')
    try:
        return st.overpass_strict(q, deadline=170)["elements"]
    except RuntimeError as err:
        print(f"  方塊 {b}: {err}")
        return []


def merge(segs: list[list[tuple[float, float]]]) -> list[list[list[tuple[float, float]]]]:
    """同名路段分群：端點相距 JOIN_M 以內就算連在一起（併查集）。回傳每群的路段清單。"""
    parent = list(range(len(segs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    ends = [(s[0], s[-1]) for s in segs]
    for i in range(len(segs)):
        for j in range(i + 1, len(segs)):
            if find(i) == find(j):
                continue
            if any(bt.hav(a, b) <= JOIN_M for a in ends[i] for b in ends[j]):
                parent[find(i)] = find(j)
    groups: dict[int, list] = {}
    for i, s in enumerate(segs):
        groups.setdefault(find(i), []).append(s)
    return list(groups.values())


def existing_names() -> dict[str, list[dict]]:
    """林業署步道：正規化名稱 → 步道（可能同名多條）。"""
    norm = lambda n: re.sub(r"(登山步道|自然步道|國家步道|步道|古道|山徑)$", "", n.replace("臺", "台").strip())
    out: dict[str, list[dict]] = {}
    for x in json.loads((DATA / "forest_trails.json").read_text(encoding="utf-8"))["trails"]:
        out.setdefault(norm(x["name"]), []).append(x)
    return out


def main() -> None:
    print("1/3 下載 OSM 步道（逐塊）")
    ways: dict[int, dict] = {}
    rels: dict[int, dict] = {}
    for k, b in enumerate(TILES + ISLANDS, 1):
        for e in fetch_tile(b):
            (ways if e["type"] == "way" else rels)[e["id"]] = e
        if k % 5 == 0:
            print(f"  {k}/{len(TILES) + len(ISLANDS)}：路段 {len(ways)}、路線關係 {len(rels)}")
    print(f"  共 路段 {len(ways)}、路線關係 {len(rels)}")

    print("2/3 合併同名路段")
    norm = lambda n: re.sub(r"(登山步道|自然步道|國家步道|步道|古道|山徑)$", "", n.replace("臺", "台").strip())
    have = existing_names()
    cands: list[dict] = []
    used_ways: set[int] = set()
    for r in rels.values():
        name = r.get("tags", {}).get("name", "").strip()
        segs = [[(g["lat"], g["lon"]) for g in m["geometry"]] for m in r.get("members", []) if m.get("type") == "way" and m.get("geometry")]
        if not name or not segs or SKIP.search(name):
            continue
        used_ways |= {m["ref"] for m in r.get("members", []) if m.get("type") == "way"}
        cands.append({"name": name, "segs": bt.stitch(segs), "osm": f"relation/{r['id']}", "kind": "route"})
    by_name: dict[str, list] = {}
    for w in ways.values():
        name = w.get("tags", {}).get("name", "").strip()
        # 已併入路線關係的路段不另列；但路段本身名稱是「…縱走」時另列（例如五指山系縱走屬於台北大縱走第三段）
        if not name or (w["id"] in used_ways and "縱走" not in name) or not KEEP.search(name) or SKIP.search(name)                 or not w.get("geometry"):
            continue
        by_name.setdefault(name, []).append((w["id"], [(g["lat"], g["lon"]) for g in w["geometry"]]))
    for name, items in by_name.items():
        for grp in merge([s for _, s in items]):
            ids = [i for i, s in items if s in grp]
            cands.append({"name": name, "segs": bt.stitch(grp), "osm": f"way/{ids[0]}", "kind": "ways"})
    trails = []
    forest_match: dict[str, dict] = {}
    for c in cands:
        dist = sum(bt.hav(a, b) for s in c["segs"] for a, b in zip(s, s[1:]))
        if dist / 1000 < MIN_KM:
            continue
        c["distance_km"] = round(dist / 1000, 2)
        same = have.get(norm(c["name"]))
        if same:
            # 跟林業署步道同名：不另外列，但若登山口在 5 公里內，留給沒有官方軌跡的林業署步道當 GPX
            pts = [p for s in c["segs"] for p in s]
            for f in same:
                if f["entrances"] and min(bt.hav((e["lat"], e["lon"]), p) for e in f["entrances"] for p in pts[::5] or pts) < 5000:
                    prev = forest_match.get(f["id"])
                    if not prev or c["distance_km"] > prev["distance_km"]:
                        forest_match[f["id"]] = c
            continue
        trails.append(c)
    for fid, c in forest_match.items():
        c["forest_id"] = fid
        trails.append(c)
    # 同名多段（例如不同縣市的同名步道）加上區分
    print(f"  候選 {len(cands)} → 保留 {len(trails)} 條（長度 ≥ {MIN_KM} 公里、不和林業署步道重複）")

    print("3/3 海拔、爬升、GPX（OpenTopoData，批次 100 點）")
    for old in TRACKS.glob("ot-*.gpx"):
        old.unlink()
    flat: list[tuple[float, float]] = []
    spans = []
    for t in trails:
        step = max(80, t["distance_km"] * 1000 / MAX_PTS)   # 80 公尺取樣、每條最多 150 點：控制海拔 API 用量
        rs = [bt.resample(s, step) for s in t["segs"] if len(s) > 1]
        spans.append((len(flat), rs))
        flat += [p for s in rs for p in s]
    print(f"  取樣點 {len(flat)}，約 {len(flat) // 100 + 1} 次查詢")
    elev = bt.elevations(flat)
    out = []
    for k, (t, (i0, rs)) in enumerate(zip(trails, spans), 1):
        segs3, up, down, i = [], 0.0, 0.0, i0
        for s in rs:
            e = elev[i:i + len(s)]
            i += len(s)
            u, d = bt.climb(e)
            up, down = up + u, down + d
            segs3.append([(la, lo, z) for (la, lo), z in zip(s, e)])
        pts = [p for s in segs3 for p in s]
        vals = [p[2] for p in pts if p[2] is not None]
        a, b = pts[0], pts[-1]
        # 登山口：兩端中海拔較低的一端（較可能在山下的道路旁）
        start, end = (a, b) if (a[2] or 0) <= (b[2] or 0) else (b, a)
        if start is b:
            up, down = down, up
        oid = re.sub(r"\D", "", t["osm"])
        fname = f"ot-{oid}.gpx"
        typ = t["osm"].split("/")[0]
        bt.write_gpx(TRACKS / fname, t["name"], segs3, [{"name": "登山口（低端）", "lat": start[0], "lon": start[1]}], int(oid), typ)
        out.append({
            "id": f"{typ[0]}{oid}", "name": t["name"], "osm": t["osm"], "file": fname,
            "distance_km": t["distance_km"], "ascent_m": round(up), "descent_m": round(down),
            "max_ele_m": round(max(vals)) if vals else None, "start_ele_m": round(start[2]) if start[2] is not None else None,
            "trailhead": {"lat": round(start[0], 6), "lon": round(start[1], 6)},
            "end": {"lat": round(end[0], 6), "lon": round(end[1], 6)},
            "segments": len(segs3),
            **({"forest_id": t["forest_id"]} if t.get("forest_id") else {}),
        })
        if k % 200 == 0:
            print(f"  {k}/{len(trails)}")
    out.sort(key=lambda x: -x["trailhead"]["lat"])
    meta = {
        "source": "步道：© OpenStreetMap contributors（ODbL），具名步道路段與 route=hiking 路線；海拔：SRTM 30 m（OpenTopoData）",
        "note": "由 OSM 同名相連路段自動合併，長度與爬升為估算；登山口取兩端中海拔較低的一端。部分步道可能已封閉或改道，出發前請查當地公告。",
        "built_at": time.strftime("%Y-%m-%d"),
        "trails": out,
    }
    (DATA / "osm_trails.json").write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"  其中 {sum(1 for x in out if x.get('forest_id'))} 條是林業署同名步道的 OSM 軌跡（沒有官方軌跡時使用）")
    print(f"完成：{len(out)} 條步道；JSON {(DATA / 'osm_trails.json').stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
