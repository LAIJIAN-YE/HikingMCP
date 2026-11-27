"""用已存的 GPX 海拔，重新計算所有路線的上升下降（不連網）。

改了爬升計算方式（scripts/build_tracks.py 的 climb）之後執行，免得重新下載海拔。
更新：tracks.json、small_tracks.json、hotsprings.json、osm_trails.json、forest_tracks.json、baiyue_approach.json、planner.json
執行：.venv\Scripts\python.exe scripts\recompute_climb.py
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("build_tracks", HERE / "build_tracks.py")
bt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bt)
DATA, TRACKS = bt.DATA, bt.TRACKS
SEG = re.compile(r"<trkseg>(.*?)</trkseg>", re.S)
ELE = re.compile(r"<trkpt [^>]*>(?:<ele>([-\d.]+)</ele>)?")


def gpx_climb(file: str) -> tuple[int, int] | None:
    p = TRACKS / file
    if not p.exists():
        return None
    up = down = 0.0
    for seg in SEG.findall(p.read_text(encoding="utf-8")):
        u, d = bt.climb([float(e) if e else None for e in ELE.findall(seg)])
        up, down = up + u, down + d
    return round(up), round(down)


def upd(obj: dict, file_key: str = "file") -> int:
    r = gpx_climb(obj[file_key]) if obj.get(file_key) else None
    if r is None:
        return 0
    obj["ascent_m"], obj["descent_m"] = r
    return 1


def main() -> None:
    n = {}
    p = DATA / "tracks.json"; d = json.loads(p.read_text(encoding="utf-8"))
    n["百岳 OSM 路段"] = sum(upd(t) for t in d["tracks"].values()); p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    p = DATA / "small_tracks.json"; d = json.loads(p.read_text(encoding="utf-8"))
    c = 0
    for e in d["peaks"].values():
        for r in e.get("routes", []):
            c += upd(r)
        if e.get("routes"):
            e["ascent_m"], e["descent_m"] = e["routes"][0]["ascent_m"], e["routes"][0]["descent_m"]
    n["小百岳路線"] = c; p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    p = DATA / "hotsprings.json"; d = json.loads(p.read_text(encoding="utf-8"))
    n["溫泉路線"] = sum(upd(r) for s in d["springs"] for r in s.get("routes", [])); p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    p = DATA / "osm_trails.json"; d = json.loads(p.read_text(encoding="utf-8"))
    n["OSM 步道"] = sum(upd(t) for t in d["trails"]); p.write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    p = DATA / "forest_tracks.json"; d = json.loads(p.read_text(encoding="utf-8"))
    n["林業署官方軌跡"] = sum(upd(t) for t in d["tracks"].values()); p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    p = DATA / "baiyue_approach.json"; d = json.loads(p.read_text(encoding="utf-8"))
    c = 0
    for a in d["peaks"].values():
        c += upd(a)
        km, up, down = a["distance_km"], a["ascent_m"], a["descent_m"]
        h, v = km / 4, up / 300 + down / 500
        a["time_up_h"] = round(max(h, v) + min(h, v) / 2, 2)
        h2, v2 = km * 2 / 4, (up + down) / 300 + (up + down) / 500
        a["round_trip_h"] = round(max(h2, v2) + min(h2, v2) / 2, 2)
    n["百岳登山口路線"] = c; p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    p = DATA / "planner.json"; d = json.loads(p.read_text(encoding="utf-8"))
    for e in d["edges"]:
        e["up"], e["down"] = (round(x) for x in bt.climb([q[2] for q in e["pts"]]))
    n["規劃路段"] = len(d["edges"]); p.write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for k, v in n.items():
        print(f"{k}：更新 {v} 筆")


if __name__ == "__main__":
    main()
