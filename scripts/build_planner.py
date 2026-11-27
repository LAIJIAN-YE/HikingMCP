"""百岳行程規劃用的路網（離線，只用已建好的百岳軌跡 + OSM 山屋位置）。

把百岳軌跡接成的路網，切成「關鍵節點」之間的路段：
- 山頭：百岳山頂（離路網 400 公尺內）
- 山屋／營地：OSM tourism=alpine_hut、wilderness_hut、camp_site（離路網 300 公尺內）
- 登山口：路網盡頭且 150 公尺內有道路
- 岔路：三條以上路段交會的點
每段記下距離、兩個方向的上升下降與軌跡點，前端用來排行程、切天數、匯出 GPX。
時間由前端依 DIN 33466 從距離與上升下降計算（可調速度倍率），不使用任何出版社的步程時間。

執行：.venv\\Scripts\\python.exe scripts\\build_planner.py
結果：data/planner.json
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
_spec = importlib.util.spec_from_file_location("build_baiyue_approach", HERE / "build_baiyue_approach.py")
ap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ap)
bt, st = ap.bt, ap.st
DATA, TRACKS = bt.DATA, bt.TRACKS
HUT_M = 300
PEAK_M = 400


def main() -> None:
    meta = json.loads((DATA / "tracks.json").read_text(encoding="utf-8"))["tracks"]
    coords = json.loads((DATA / "peak_coords.json").read_text(encoding="utf-8"))
    area = {p["name"]: p["route"] for p in json.loads((DATA / "baiyue.json").read_text(encoding="utf-8"))}

    # 1. 路網（與 build_baiyue_approach 相同：段內相鄰點相連、不同路線 40 公尺內相連）
    pos, label, adj, seg_ends = [], [], {}, []

    def link(a, b):
        if a == b or any(x == b for x, _ in adj.get(a, [])):
            return
        d = bt.hav(pos[a][:2], pos[b][:2])
        adj.setdefault(a, []).append((b, d))
        adj.setdefault(b, []).append((a, d))

    for slug, t in meta.items():
        text = (TRACKS / t["file"]).read_text(encoding="utf-8")
        for seg in ap.SEG.findall(text):
            pts = [(float(a), float(b), float(c) if c else None) for a, b, c in ap.TRKPT.findall(seg)]
            if len(pts) < 2:
                continue
            base = len(pos)
            pos.extend(pts)
            label.extend([t["name"]] * len(pts))
            for i in range(base, base + len(pts) - 1):
                link(i, i + 1)
            seg_ends += [base, base + len(pts) - 1]
    cell = 0.0006
    grid: dict[tuple[int, int], list[int]] = {}
    for i, (la, lo, _) in enumerate(pos):
        grid.setdefault((int(la / cell), int(lo / cell)), []).append(i)
    for i, (la, lo, _) in enumerate(pos):
        ci, cj = int(la / cell), int(lo / cell)
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for j in grid.get((ci + di, cj + dj), []):
                    if j > i and label[j] != label[i] and bt.hav(pos[i][:2], pos[j][:2]) <= ap.JOIN_M:
                        link(i, j)

    def nearest(lat, lon, limit):
        best, bd = None, limit
        ci, cj = int(lat / cell), int(lon / cell)
        r = int(limit / 60) + 1
        for di in range(-r, r + 1):
            for dj in range(-r, r + 1):
                for j in grid.get((ci + di, cj + dj), []):
                    d = bt.hav((lat, lon), pos[j][:2])
                    if d < bd:
                        best, bd = j, d
        return best

    # 2. 關鍵節點
    key: dict[int, dict] = {}
    for name, c in coords.items():
        j = nearest(c["lat"], c["lon"], PEAK_M)
        if j is not None:
            key[j] = {"name": name, "kind": "peak"}
    print("山屋／營地（OSM）")
    raw = st.overpass_strict('[out:json][timeout:120];nwr["tourism"~"^(alpine_hut|wilderness_hut|camp_site)$"]["name"](22.2,120.5,24.8,121.7);out center tags;',
                             deadline=130)
    huts = 0
    for e in raw["elements"]:
        la = e.get("lat") or e.get("center", {}).get("lat")
        lo = e.get("lon") or e.get("center", {}).get("lon")
        # 資安審查：去掉控制字元並限制長度，避免匯出的 GPX 變成不合法 XML
        name = re.sub(r"[\x00-\x1f\x7f\u2028\u2029]", "", e.get("tags", {}).get("name", "")).strip()[:60]
        if not la or not name:
            continue
        j = nearest(la, lo, HUT_M)
        if j is not None and j not in key:
            kind = "camp" if e["tags"].get("tourism") == "camp_site" else "hut"
            key[j] = {"name": name, "kind": kind}
            huts += 1
    dead = [e for e in seg_ends if len(adj.get(e, [])) <= 1]
    flags = ap.near_road([pos[e][:2] for e in dead])
    for e, ok in zip(dead, flags):
        if ok and e not in key:
            key[e] = {"name": "", "kind": "trailhead"}
    for i, nb in adj.items():
        if len(nb) >= 3 and i not in key:
            key[i] = {"name": "", "kind": "junction"}
    print(f"  關鍵節點：山頭 {sum(v['kind'] == 'peak' for v in key.values())}、山屋營地 {huts}、"
          f"登山口 {sum(v['kind'] == 'trailhead' for v in key.values())}、岔路 {sum(v['kind'] == 'junction' for v in key.values())}")

    # 3. 關鍵節點之間的路段：從每個關鍵節點沿路網走到下一個關鍵節點
    ids = {k: n for n, k in enumerate(sorted(key))}
    edges, seen = [], set()
    for k in key:
        for nb, _ in adj.get(k, []):
            path, prev, cur = [k], k, nb
            while cur not in key:
                path.append(cur)
                nxt = [x for x, _ in adj.get(cur, []) if x != prev]
                if not nxt:
                    break
                prev, cur = cur, nxt[0]
            if cur not in key:
                continue
            path.append(cur)
            a, b = ids[k], ids[cur]
            sig = (min(a, b), max(a, b), len(path))
            if a == b or sig in seen:
                continue
            seen.add(sig)
            pts = [pos[i] for i in path]
            dist = sum(bt.hav(p[:2], q[:2]) for p, q in zip(pts, pts[1:]))
            up, down = bt.climb([p[2] for p in pts])
            edges.append({"a": a, "b": b, "km": round(dist / 1000, 3), "up": round(up), "down": round(down),
                          "pts": [[round(p[0], 5), round(p[1], 5), round(p[2]) if p[2] is not None else None] for p in pts]})
    nodes = []
    for k, n in sorted(ids.items(), key=lambda x: x[1]):
        v = key[k]
        nodes.append({"id": n, "name": v["name"], "kind": v["kind"], "lat": round(pos[k][0], 5), "lon": round(pos[k][1], 5),
                      "ele": round(pos[k][2]) if pos[k][2] is not None else None, "route": label[k]})
    # 沒名字的節點依位置命名：登山口用所在路線名，岔路標「岔路」
    for n in nodes:
        if not n["name"]:
            n["name"] = f"{n['route']}登山口" if n["kind"] == "trailhead" else f"{n['route']}岔路"

    # 4. 連通的區塊（前端用來選「主路線」），以區塊內最多的路線名稱命名
    parent = list(range(len(nodes)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for e in edges:
        parent[find(e["a"])] = find(e["b"])
    comps: dict[int, list[int]] = {}
    for n in nodes:
        comps.setdefault(find(n["id"]), []).append(n["id"])
    groups = []
    for members in comps.values():
        peaks = [nodes[m]["name"] for m in members if nodes[m]["kind"] == "peak"]
        if not peaks:
            continue
        names: dict[str, int] = {}
        for pk in peaks:
            ar = area.get(pk, "")
            names[ar] = names.get(ar, 0) + 1
        title = "、".join(n for n in sorted(names, key=names.get, reverse=True)[:2] if n) or nodes[members[0]]["route"]
        groups.append({"name": title, "peaks": peaks, "nodes": sorted(members)})
    groups.sort(key=lambda g: -len(g["peaks"]))
    out = {
        "source": "路網：百岳軌跡（© OpenStreetMap contributors，ODbL；海拔 SRTM 30 m）；山屋營地：OSM tourism=alpine_hut／wilderness_hut／camp_site",
        "note": "時間由距離與上升下降依 DIN 33466 計算並乘上速度倍率，不是任何出版社的步程時間；路網只含 OSM 上有的百岳路線。",
        "built_at": time.strftime("%Y-%m-%d"),
        "nodes": nodes, "edges": edges, "groups": groups,
    }
    (DATA / "planner.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"完成：節點 {len(nodes)}、路段 {len(edges)}、區塊 {len(groups)}；檔案 {(DATA / 'planner.json').stat().st_size // 1024} KB")
    for g in groups[:8]:
        print(f"  {g['name']}：{len(g['peaks'])} 座百岳、{len(g['nodes'])} 節點")


if __name__ == "__main__":
    main()
