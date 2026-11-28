r"""找出「步道」清單裡跟小百岳、中級山重複的步道（離線建置）。

結果存進 src/hiking_mcp/data/trail_dupes.json：{"forest": {步道 id: 山名}, "osm": {...}}，
網頁的「步道」清單據此隱藏這些步道（資料本身不刪，MCP 查詢仍找得到）。

判定為重複（任一成立）：
- 步道名稱含山名（例如「大屯山步道」），而且軌跡經過山頂 400 公尺內；
- 軌跡經過山頂 150 公尺內，而且軌跡最高點就在山頂 250 公尺內（這條步道就是登那座山的路）。
  古道、國家步道、步道群、縱走或超過 8 公里的路線只是途中經過山頂，這一條不適用。
沒有軌跡的林業署步道：名稱含山名、且登山口在山頂 5 公里內。
山頂：小百岳 100 座；中級山只算有登頂路線的（沒路線的中級山，步道仍是唯一的路線資訊，不隱藏）。

執行：.venv\Scripts\python.exe scripts\build_trail_dupes.py
"""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from hiking_mcp import extras  # noqa: E402

DATA = ROOT / "src" / "hiking_mcp" / "data"
TRACKS = DATA / "tracks"
PT = re.compile(r'<trkpt lat="([-\d.]+)" lon="([-\d.]+)">(?:<ele>([-\d.]+)</ele>)?')


def hav(a, b) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


def track(file: str) -> list[tuple[float, float, float | None]]:
    f = TRACKS / file
    if not f.exists():
        return []
    return [(float(a), float(b), float(c) if c else None) for a, b, c in PT.findall(f.read_text(encoding="utf-8"))]


def summits() -> list[tuple[str, str, tuple[float, float]]]:
    out = []
    for p in extras.small100()["peaks"]:
        c = p.get("coords") or {}
        if "lat" in c:
            names = [p["name"]] + [a for a in p.get("alias", "").split("、") if a]
            out.extend((f"小百岳 {p['name']}", n, (c["lat"], c["lon"])) for n in names)
    for p in extras.mid_peaks()["peaks"]:
        if p["tracks"]:
            out.append((f"中級山 {p['name']}", p["name"], (p["lat"], p["lon"])))
    return out


LONG = re.compile(r"古道|國家步道|步道群|天際線|縱走|連峰|稜線")


def match(name: str, pts, entrances, peaks, km: float | None = None) -> str | None:
    """回傳重複的山（名稱有含山名的優先，其次離軌跡最近的）；不重複回 None。"""
    hits = []   # (名稱不含山名, 距離, 標籤)
    if pts:
        top = max((p for p in pts if p[2] is not None), key=lambda p: p[2], default=None)
        # 古道、國家步道、縱走或很長的路線只是途中經過山頂，名稱沒有山名就不算重複
        long_trail = bool(LONG.search(name)) or (km or 0) > 8
        for label, pname, s in peaks:
            if not any(abs(p[0] - s[0]) < 0.01 and abs(p[1] - s[1]) < 0.01 for p in pts[::5] + pts[-1:]):
                continue   # 粗略範圍先排除遠的山，省時間
            d = min(hav(p[:2], s) for p in pts)
            named = len(pname) >= 2 and pname in name
            if named and d <= 400:
                hits.append((0, d, label))
            elif not long_trail and d <= 150 and top and hav(top[:2], s) <= 250:
                hits.append((1, d, label))
    else:
        for label, pname, s in peaks:
            if len(pname) >= 2 and pname in name:
                d = min((hav((e["lat"], e["lon"]), s) for e in entrances), default=1e9)
                if d <= 5000:
                    hits.append((0, d, label))
    return min(hits)[2] if hits else None


def main() -> None:
    peaks = summits()
    forest, osm = {}, {}
    for t in extras.forest_trails()["trails"]:
        m = match(t["name"], track(t["gpx"]["file"]) if t.get("gpx") else [], t["entrances"], peaks, t.get("length_km"))
        if m:
            forest[t["id"]] = m
    for t in extras.osm_trails()["trails"]:
        m = match(t["name"], track(t["file"]), [], peaks, t["distance_km"])
        if m:
            osm[t["id"]] = m
    meta = {"note": "「步道」清單隱藏的步道：與小百岳或中級山（有登頂路線者）重複。由 scripts/build_trail_dupes.py 產生。",
            "forest": forest, "osm": osm}
    (DATA / "trail_dupes.json").write_text(json.dumps(meta, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"林業署 {len(forest)}／{len(extras.forest_trails()['trails'])} 條、OSM {len(osm)}／{len(extras.osm_trails()['trails'])} 條重複")


if __name__ == "__main__":
    main()
